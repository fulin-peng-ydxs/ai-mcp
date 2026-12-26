package local.mcp;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.*;
import java.net.*;
import java.util.*;
import java.nio.charset.StandardCharsets;

public final class Redis extends Service {
    public static void main(String[] args) throws Exception { new Redis().serve(args); }
    Redis() {
        super("redis");
        for(String name:Arrays.asList("scan_keys","keys")) {
            tool(name,"One SCAN page. Pass a business key pattern. Repeat with cursor until 0. COUNT is a hint.",
                false,"pattern:string","cursor?:string","limit?:integer");
        }
        tool("get","Read a key with its type and TTL.",false,"key:string");
        tool("ttl","Read TTL in seconds. -1 means persistent, -2 missing.",false,"key:string");
        tool("set","Preview SET, optionally with TTL seconds. dry_run=false executes.",true,
            "key:string","value:string","ttl_seconds?:integer","dry_run?:boolean");
        tool("del","Preview DEL of one key. dry_run=false executes.",true,"key:string","dry_run?:boolean");
        tool("execute_command","Run a permitted Redis read or preview a permitted write. Only dry_run=false writes.",
            true,"command:string","dry_run?:boolean");
    }

    @Override void restrictTools() {
        super.restrictTools();
        tool("execute_command","Read-only commands from the configured allowlist.",false,"command:string");
    }

    static class Client implements AutoCloseable {
        final Socket socket=new Socket();
        final BufferedInputStream in;
        final BufferedOutputStream out;
        Client(Source s) throws Exception {
            try {
                String password=s.password();
                socket.connect(new InetSocketAddress(s.host(),s.port()),5000);
                socket.setSoTimeout(8000);
                in=new BufferedInputStream(socket.getInputStream());
                out=new BufferedOutputStream(socket.getOutputStream());
                if(!password.isEmpty()) {
                    if(s.connection.has("username")) send("AUTH",text(s.connection,"username"),password);
                    else send("AUTH",password);
                }
                int db=number(s.connection,"database",0,0,65535);
                if(db!=0) send("SELECT",String.valueOf(db));
            } catch(Exception ex) { socket.close(); throw ex; }
        }
        Object send(String... args) throws Exception {
            sendCommand(out,args);
            return readReply(in,0,new int[]{4194304});
        }
        public void close() throws IOException { socket.close(); }
    }

    Object invoke(Source s,String name,JsonNode args) throws Exception {
        String key=args.path("key").asText();
        String[] cmd=null;
        if(name.equals("set")) {
            int ttl=number(args,"ttl_seconds",0,0,Integer.MAX_VALUE);
            String val=args.get("value").textValue();
            cmd=ttl>0?new String[]{"SET",key,val,"EX",Integer.toString(ttl)}:new String[]{"SET",key,val};
        } else if(name.equals("del")) cmd=new String[]{"DEL",key};
        else if(name.equals("execute_command")) cmd=parseCommand(text(args,"command"));
        if(cmd!=null) {
            String op=cmd[0].toUpperCase(Locale.ROOT);
            check(op.matches("[A-Z][A-Z0-9_.]+") && !Arrays.asList("SELECT","AUTH","HELLO","SWAPDB","KEYS").contains(op),"unsupported_command");
            if(s.policy.has("commands")) check(contains(s.policy.get("commands"),op),"command_denied");
            if(!READ_COMMANDS.contains(op)) {
                s.allowWrite(op);
                if(flag(args,"dry_run",true)) return obj("dry_run",true,"operation",op,"executed",false);
            }
        }
        try(Client c=new Client(s)) {
            if(cmd!=null) return obj("value",c.send(cmd));
            if(name.equals("health_check")) {
                check("PONG".equals(c.send("PING")),"ping_failed");
                return obj("connected",true,"writable",s.writable);
            }
            if(name.equals("scan_keys") || name.equals("keys")) {
                int limit=number(args,"limit",Math.min(100,s.maxRows),1,s.maxRows);
                String cursor=args.path("cursor").asText("0");
                check(cursor.matches("[0-9]{1,20}"),"invalid_cursor");
                List<?> row=(List<?>)c.send("SCAN",cursor,"MATCH",text(args,"pattern"),"COUNT",Integer.toString(limit));
                return obj("cursor",row.get(0),"keys",row.get(1));
            }
            if(name.equals("ttl")) return obj("ttl",c.send("TTL",key));
            String type=(String)c.send("TYPE",key);
            Object value;
            switch(type) {
                case "string":value=c.send("GET",key);break;
                case "hash":
                    List<?> pairs=(List<?>)c.send("HGETALL",key);
                    Map<Object,Object> hash=new LinkedHashMap<>();
                    for(int i=0;i<pairs.size();i+=2) hash.put(pairs.get(i),pairs.get(i+1));
                    value=hash;break;
                case "list":value=c.send("LRANGE",key,"0","99");break;
                case "set":value=c.send("SMEMBERS",key);break;
                case "zset":value=c.send("ZRANGE",key,"0","99","WITHSCORES");break;
                case "none":value=null;break;
                default:throw new Refused("unsupported_type");
            }
            return obj("type",type,"value",value,"ttl",c.send("TTL",key));
        }
    }

    private static void sendCommand(OutputStream out, String... words) throws IOException {
        StringBuilder sb = new StringBuilder();
        sb.append('*').append(words.length).append("\r\n");
        for (String word : words) {
            byte[] bytes = word.getBytes(StandardCharsets.UTF_8);
            sb.append('$').append(bytes.length).append("\r\n").append(word).append("\r\n");
        }
        out.write(sb.toString().getBytes(StandardCharsets.UTF_8));
        out.flush();
    }

    private static Object readReply(InputStream in,int depth,int[] budget) throws IOException {
        check(depth<=16 && --budget[0]>0,"response_too_large");
        int b = in.read();
        if (b == -1) {
            throw new IOException("Connection closed by server");
        }
        char type = (char) b;
        String line = readLine(in);
        if (type == '+') {
            return line;
        }
        if (type == '-') {
            throw new Refused("redis_rejected");
        }
        if (type == ':') {
            return Long.parseLong(line);
        }
        if (type == '$') {
            int len = Integer.parseInt(line);
            if (len == -1) {
                return null;
            }
            check(len>=0 && (budget[0]-=len)>=0,"response_too_large");
            byte[] data = new byte[len];
            int read = 0;
            while (read < len) {
                int n = in.read(data, read, len - read);
                if (n == -1) {
                    throw new IOException("Unexpected end of stream");
                }
                read += n;
            }
            in.read(); // \r
            in.read(); // \n
            return new String(data, StandardCharsets.UTF_8);
        }
        if (type == '*') {
            int count = Integer.parseInt(line);
            if (count == -1) {
                return null;
            }
            check(count>=0 && count<=50000,"response_too_large");
            List<Object> list = new ArrayList<>();
            for (int i = 0; i < count; i++) {
                list.add(readReply(in,depth+1,budget));
            }
            return list;
        }
        throw new IOException("Unknown RESP type: " + (char) type);
    }

    private static String readLine(InputStream in) throws IOException {
        StringBuilder sb = new StringBuilder();
        int c;
        while ((c = in.read()) != -1) {
            if (c == '\r') {
                in.read(); // \n
                return sb.toString();
            }
            check(sb.length()<65536,"response_too_large");
            sb.append((char) c);
        }
        throw new IOException("Unexpected end of stream while reading line");
    }

    private static String[] parseCommand(String cmd) {
        List<String> parts = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        boolean inQuote = false;
        char quoteChar = 0;
        for (int i = 0; i < cmd.length(); i++) {
            char c = cmd.charAt(i);
            if (inQuote) {
                if (c == quoteChar) {
                    inQuote = false;
                } else {
                    cur.append(c);
                }
            } else if (c == '"' || c == '\'') {
                inQuote = true;
                quoteChar = c;
            } else if (c == ' ' || c == '\t') {
                if (cur.length() > 0) {
                    parts.add(cur.toString());
                    cur.setLength(0);
                }
            } else {
                cur.append(c);
            }
        }
        if (cur.length() > 0) {
            parts.add(cur.toString());
        }
        check(!inQuote,"unclosed_quote");
        if (parts.isEmpty()) {
            throw new IllegalArgumentException("Empty command");
        }
        return parts.toArray(new String[0]);
    }

    private static final java.util.Set<String> READ_COMMANDS = new java.util.HashSet<>(Arrays.asList(
            "PING", "ECHO", "INFO", "DBSIZE", "TIME", "LASTSAVE", "ROLE",
            "GET", "MGET", "GETRANGE", "STRLEN", "EXISTS", "TYPE", "TTL", "PTTL", "SCAN",
            "HGET", "HMGET", "HGETALL", "HEXISTS", "HLEN", "HKEYS", "HVALS", "HSTRLEN", "HSCAN",
            "LINDEX", "LLEN", "LRANGE", "LPOS",
            "SCARD", "SISMEMBER", "SMISMEMBER", "SMEMBERS", "SRANDMEMBER", "SSCAN", "SDIFF", "SINTER", "SUNION",
            "ZCARD", "ZCOUNT", "ZLEXCOUNT", "ZRANGE", "ZRANGEBYSCORE", "ZRANGEBYLEX", "ZREVRANGE",
            "ZREVRANGEBYSCORE", "ZREVRANGEBYLEX", "ZRANK", "ZREVRANK", "ZSCORE", "ZMSCORE", "ZSCAN",
            "XLEN", "XRANGE", "XREVRANGE", "XINFO", "BITCOUNT", "BITPOS", "GETBIT", "DUMP"
    ));

}
