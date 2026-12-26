package local.mcp;

import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.databind.*;
import com.fasterxml.jackson.databind.node.*;
import java.io.*;
import java.nio.file.*;
import java.nio.file.attribute.*;
import java.sql.SQLException;
import java.util.*;
import java.util.concurrent.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** A single STDIO connection. A source and its permissions are resolved on each request. */
public abstract class Service {
    static final ObjectMapper JSON = new ObjectMapper()
        .enable(JsonParser.Feature.STRICT_DUPLICATE_DETECTION)
        .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
    final String engine;
    final Map<String,ObjectNode> tools = new LinkedHashMap<>();
    final Path folder;
    String project;
    boolean readOnly;
    private final ExecutorService workers = new ThreadPoolExecutor(0,4,20,TimeUnit.SECONDS,
        new SynchronousQueue<Runnable>(), r -> { Thread t=new Thread(r,"db-call"); t.setDaemon(true); return t; });

    static class Refused extends RuntimeException {
        Refused(String code) { super(code); }
    }
    static void check(boolean ok,String code) { if (!ok) throw new Refused(code); }
    static ObjectNode obj(Object... pairs) {
        ObjectNode out=JSON.createObjectNode();
        for(int i=0;i<pairs.length;i+=2) out.set((String)pairs[i],JSON.valueToTree(pairs[i+1]));
        return out;
    }
    static String text(JsonNode n,String key) {
        String v=n.path(key).textValue();
        check(v!=null && !v.trim().isEmpty(),"missing_"+key);
        return v;
    }
    static int number(JsonNode n,String key,int fallback,int min,int max) {
        if(!n.has(key)) return fallback;
        JsonNode v=n.get(key);
        check(v.isIntegralNumber() && v.canConvertToInt() && v.asInt()>=min && v.asInt()<=max,"invalid_"+key);
        return v.intValue();
    }
    static boolean flag(JsonNode n,String key,boolean fallback) {
        if(!n.has(key)) return fallback;
        check(n.get(key).isBoolean(),"invalid_"+key);
        return n.get(key).booleanValue();
    }
    static String id(String name) {
        check(name.matches("[a-z0-9][a-z0-9_-]{0,79}"),"invalid_id");
        return name;
    }
    static JsonNode read(Path path) throws IOException {
        check(!Files.isSymbolicLink(path.getParent()) && Files.isRegularFile(path,LinkOption.NOFOLLOW_LINKS)
            && !Files.isSymbolicLink(path.getParent().getParent()),"missing_private_file");
        PosixFileAttributes attr=Files.readAttributes(path,PosixFileAttributes.class,LinkOption.NOFOLLOW_LINKS);
        check(attr.owner().getName().equals(System.getProperty("user.name"))
            && PosixFilePermissions.toString(attr.permissions()).endsWith("------"), "private_file_permissions");
        return JSON.readTree(Files.readAllBytes(path));
    }
    static boolean contains(JsonNode array,String name) {
        if(array.isArray()) for(JsonNode s:array) if(name.equals(s.textValue())) return true;
        return false;
    }
    Service(String engine) {
        this.engine=engine;
        folder=Paths.get("config",engine);
        tool("list_datasources","List enabled source IDs and effective write switches, without credentials.",false);
        tool("health_check","Check target identity and connectivity for one datasource.",false);
    }
    void tool(String name,String description,boolean write,String... fields) {
        ObjectNode props=obj();
        List<String> required=new ArrayList<>();
        if(!name.equals("list_datasources")) {
            props.set("datasource",obj("type","string","description","Exact ID returned by list_datasources"));
            required.add("datasource");
        }
        for(String spec:fields) {
            String[] f=spec.split(":");
            boolean optional=f[0].endsWith("?");
            String key=f[0].replace("?","");
            if(!optional) required.add(key);
            props.set(key,obj("type",f[1]));
        }
        tools.put(name,obj("name",name,"description",description,
            "inputSchema",obj("type","object","properties",props,"required",required,"additionalProperties",false),
            "annotations",obj("readOnlyHint",!write,"destructiveHint",write)));
    }
    final class Source {
        final String name;
        final JsonNode connection, policy;
        final boolean writable;
        final int maxRows, maxAffected;
        Source(String name) throws IOException {
            this.name=id(name);
            if(project!=null) {
                JsonNode binding=read(Paths.get("config","projects",project+".json"));
                check(contains(binding.path("sources").path(engine),name),"source_not_in_project");
            }
            JsonNode cfg=read(folder.resolve(name+".json"));
            check(name.equals(cfg.path("id").textValue()) && flag(cfg,"enabled",false),"source_disabled");
            connection=cfg.path("connection");
            policy=cfg.path("policy");
            check(connection.isObject() && policy.isObject(),"bad_profile");
            writable=!readOnly && flag(policy,"writable",false);
            maxRows=number(policy,"maxQueryRows",1000,1,100000);
            maxAffected=number(policy,"maxAffectedRows",1000,1,100000);
        }
        String password() throws IOException {
            JsonNode v=read(Paths.get("secrets",engine,name+".json")).path("password");
            check(v.isTextual() && (engine.equals("redis") || !v.asText().isEmpty()),"missing_password");
            return v.textValue();
        }
        String host() {
            String host=text(connection,"host");
            check(host.matches("[A-Za-z0-9_.-]+"),"invalid_host");
            return host;
        }
        int port() {
            check(connection.has("port"),"missing_port");
            return number(connection,"port",-1,1,65535);
        }
        void allowWrite(String operation) {
            check(writable && contains(policy.path("writes"),operation),"write_denied");
        }
        boolean allowTool(String name) {
            return !policy.has("tools") || contains(policy.get("tools"),name);
        }
    }
    private List<ObjectNode> sources() throws Exception {
        List<ObjectNode> list=new ArrayList<>();
        try(DirectoryStream<Path> files=Files.newDirectoryStream(folder,"*.json")) {
            for(Path path:files) {
                String name=path.getFileName().toString().replaceFirst("\\.json$","");
                try {
                    Source source=new Source(name);
                    list.add(obj("id",name,"writable",source.writable));
                } catch(Exception invalid) { /* Invalid, disabled and out-of-project sources are invisible. */ }
            }
        }
        list.sort(Comparator.comparing(n->n.get("id").asText()));
        return list;
    }
    abstract Object invoke(Source source,String name,JsonNode args) throws Exception;
    private Object call(JsonNode params) throws Exception {
        String name=text(params,"name");
        JsonNode tool=tools.get(name);
        check(tool!=null,"unknown_tool");
        JsonNode args=params.has("arguments")?params.get("arguments"):obj();
        JsonNode schema=tool.get("inputSchema");
        check(args.isObject(),"invalid_arguments");
        for(JsonNode r:schema.get("required")) check(args.has(r.asText()),"missing_argument");
        Iterator<String> names=args.fieldNames();
        while(names.hasNext()) {
            String field=names.next();
            JsonNode val=args.get(field);
            String type=schema.get("properties").path(field).path("type").asText();
            check(("string".equals(type) && val.isTextual()) || ("boolean".equals(type) && val.isBoolean())
                || ("integer".equals(type) && val.isIntegralNumber()),"invalid_argument");
        }
        if(name.equals("list_datasources")) return obj("engine",engine,"sources",sources());
        Source source=new Source(text(args,"datasource"));
        check(source.allowTool(name),"tool_denied");

        Object result=invoke(source,name,args);
        return obj("datasource",source.name,"result",result);
    }
    private ObjectNode execute(JsonNode p) throws Exception {
        Future<Object> future=null;
        Object value;
        boolean failed=false;
        try {
            future=workers.submit(()->call(p));
            value=future.get(24,TimeUnit.SECONDS);
        } catch(Exception ex) {
            failed=true;
            Throwable t=ex instanceof ExecutionException?ex.getCause():ex;
            String code="operation_failed";
            if(t instanceof Refused) code=t.getMessage();
            else if(t instanceof SQLException) code="database_error_"+((SQLException)t).getErrorCode();
            else if(t instanceof TimeoutException) code="timeout_result_unknown";
            else if(t instanceof RejectedExecutionException) code="busy";
            else if(t instanceof IOException) code="io_or_config_error";
            else if(t instanceof LinkageError || t instanceof ClassNotFoundException) code="driver_unavailable";
            value=obj("error",code);
            if(future!=null) future.cancel(true);
        }
        String body=JSON.writeValueAsString(value);
        if(body.getBytes(UTF_8).length>4194304) {
            failed=true;
            body="{\"error\":\"response_too_large\"}";
        }
        return obj("isError",failed,"content",Collections.singletonList(obj("type","text","text",body)));
    }
    ObjectNode handle(JsonNode req) throws Exception {
        if(!req.has("id")) return null;
        ObjectNode response=obj("jsonrpc","2.0","id",req.get("id"));
        JsonNode p=req.path("params");
        Object result;
        switch(req.path("method").asText()) {
            case "initialize":
                String protocol=p.path("protocolVersion").asText();
                if(!Arrays.asList("2024-11-05","2025-03-26","2025-06-18","2025-11-25").contains(protocol))
                    protocol="2025-11-25";
                result=obj("serverInfo",obj("name",engine+"-mcp","version","1.0"),
                    "capabilities",obj("tools",obj()),"protocolVersion",protocol);
                break;
            case "ping":result=obj();break;
            case "tools/list":result=obj("tools",tools.values());break;
            case "tools/call":result=execute(p);break;
            default:response.set("error",obj("code",-32601,"message","Method not found"));return response;
        }
        response.set("result",JSON.valueToTree(result));
        return response;
    }
    void restrictTools() {
        tools.values().removeIf(t -> t.at("/annotations/destructiveHint").asBoolean());
    }

    void serve(String[] args) throws Exception {
        for(int i=0;i<args.length;i++) {
            if(args[i].equals("--project")) project=id(args[++i]);
            else if(args[i].equals("--read-only")) readOnly=true;
            else throw new IllegalArgumentException("Unknown option");
        }
        if(readOnly) restrictTools();
        PrintStream protocol=System.out;
        System.setOut(new PrintStream(new OutputStream(){public void write(int b) {}}));
        BufferedReader reader=new BufferedReader(new InputStreamReader(System.in,UTF_8));
        for(String line;(line=reader.readLine())!=null;) {
            try {
                ObjectNode response=handle(JSON.readTree(line));
                if(response!=null) protocol.println(JSON.writeValueAsString(response));
            } catch(Exception badRequest) {
                protocol.println("{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32700,\"message\":\"Invalid request\"}}");
            }
        }
        workers.shutdownNow();
    }
}
