package local.mcp;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.sql.*;
import java.util.*;
import java.util.regex.*;
import net.sf.jsqlparser.parser.CCJSqlParserUtil;
import net.sf.jsqlparser.statement.update.Update;
import net.sf.jsqlparser.statement.delete.Delete;

public abstract class JdbcService extends Service {
    private static final Set<String> DDL=new HashSet<>(Arrays.asList("CREATE","ALTER","DROP","TRUNCATE","COMMENT"));
    private static final Set<String> DML=new HashSet<>(Arrays.asList("INSERT","UPDATE","DELETE","MERGE"));
    private static final Pattern WORD=Pattern.compile("[A-Z_][A-Z0-9_$]*");
    JdbcService(String engine) {
        super(engine);
        tool("list_tables","List tables, capped at the source row limit.",false,"limit?:integer");
        tool("describe_table","Describe one table in the selected source.",false,"table:string");
        tool("query_sql","Read one SELECT or WITH query, with a row limit.",false,"sql:string","limit?:integer");
        tool("execute_sql","Preview a permitted write. Only dry_run=false executes. DDL and time series writes may not roll back.",
            true,"sql:string","dry_run?:boolean");
    }
    abstract Connection open(Source s) throws Exception;
    abstract Object metadata(Connection c,Source s,String name,JsonNode args,int limit) throws Exception;
    abstract String healthSql();
    abstract String limited(String sql,int limit);
    abstract boolean transactional();
    static String identifier(String id) {
        check(id.matches("[A-Za-z_][A-Za-z0-9_$]{0,127}"),"invalid_identifier");
        return id;
    }
    static List<ObjectNode> rows(ResultSet r,int limit) throws Exception {
        List<ObjectNode> values=new ArrayList<>();
        ResultSetMetaData m=r.getMetaData();
        int size=0;
        while(values.size()<limit && r.next()) {
            ObjectNode row=obj();
            for(int i=1;i<=m.getColumnCount();i++) {
                Object value=r.getObject(i);
                String key=m.getColumnLabel(i);
                if(value==null || value instanceof Number || value instanceof Boolean)
                    row.set(key,JSON.valueToTree(value));
                else if(value instanceof Blob || value instanceof byte[]) row.put(key,"[binary]");
                else {
                    String v=r.getString(i);
                    if(v!=null) size+=v.length();
                    check(size<4000000,"response_too_large");
                    row.put(key,v);
                }
            }
            values.add(row);
        }
        return values;
    }
    static List<ObjectNode> select(Connection conn,String sql,int limit) throws Exception {
        try(Statement st=conn.createStatement()) {
            try { st.setQueryTimeout(15); } catch(SQLException unsupported) { /* outer deadline still applies */ }
            try(ResultSet rs=st.executeQuery(sql)) { return rows(rs,limit); }
        }
    }
    // Exclude string literals and quoted identifiers from policy tokens. Disallow comments and multiple statements.
    static List<String> tokens(String sql) {
        check(!sql.isEmpty() && sql.length()<=131072 && !sql.contains(";") && !sql.contains("--")
            && !sql.contains("/*") && !sql.contains("*/") && sql.indexOf(0)<0,"single_statement_required");
        StringBuilder plain=new StringBuilder();
        char quote=0;
        for(int i=0;i<sql.length();i++) {
            char ch=sql.charAt(i);
            if(quote!=0) {
                if(ch==quote) {
                    if(i+1<sql.length() && sql.charAt(i+1)==quote) i++;
                    else quote=0;
                }
            } else if(ch=='\'' || ch=='"' || ch=='`') {
                quote=ch;
                plain.append(' ');
            } else plain.append(ch);
        }
        check(quote==0,"unclosed_quote");
        Matcher m=WORD.matcher(plain.toString().toUpperCase(Locale.ROOT));
        List<String> words=new ArrayList<>();
        while(m.find()) words.add(m.group());
        check(!words.isEmpty() && Character.isLetter(sql.charAt(0)),"invalid_sql");
        return words;
    }
    String validate(Source s,String sql,boolean write) throws Exception {
        List<String> words=tokens(sql);
        String op=words.get(0);
        for(String word:words) {
            check(!contains(s.policy.path("forbidden"),word),"forbidden_keyword");
            if(!write) check(!DDL.contains(word) && !DML.contains(word)
                && !Arrays.asList("INTO","CALL","EXEC","EXECUTE","GRANT","REVOKE","FOR","LOCK","NEXTVAL").contains(word),"query_only");
        }
        if(!write) {
            check((op.equals("SELECT") || op.equals("WITH")) && contains(s.policy.path("queries"),op),"query_only");
            return op;
        }
        check(DML.contains(op) || DDL.contains(op),"unsupported_write");
        s.allowWrite(op);
        if(flag(s.policy,"requireWhere",true) && (op.equals("UPDATE") || op.equals("DELETE"))) {
            net.sf.jsqlparser.statement.Statement stmt;
            try { stmt=CCJSqlParserUtil.parse(sql); }
            catch(Exception ex) { throw new Refused("unsupported_write_syntax"); }
            check((stmt instanceof Update && ((Update)stmt).getWhere()!=null)
                || (stmt instanceof Delete && ((Delete)stmt).getWhere()!=null),"where_required");
        }
        return op;
    }
    Object invoke(Source s,String name,JsonNode args) throws Exception {
        int limit=number(args,"limit",s.maxRows,1,s.maxRows);
        boolean write=name.equals("execute_sql");
        String sql=null, op=null;
        boolean tx=false;
        if(write || name.equals("query_sql")) {
            sql=text(args,"sql").trim().replaceFirst(";$","").trim();
            op=validate(s,sql,write);
            tx=transactional() && DML.contains(op);
            if(write && flag(args,"dry_run",true))
                return obj("dry_run",true,"operation",op,"transactional",tx,"executed",false);
        }
        try(Connection conn=open(s)) {
            if(name.equals("health_check")) {
                check(!select(conn,healthSql(),1).isEmpty(),"health_failed");
                return obj("connected",true,"writable",s.writable);
            }
            if(name.equals("query_sql")) return select(conn,limited(sql,limit),limit);
            if(!write) return metadata(conn,s,name,args,limit);
            if(tx) conn.setAutoCommit(false);
            try(Statement st=conn.createStatement()) {
                if(tx) st.setQueryTimeout(15);
                int n=st.executeUpdate(sql);
                if(tx) {
                    check(n>=0 && n<=s.maxAffected,"affected_row_limit");
                    check(!Thread.currentThread().isInterrupted(),"cancelled");
                    conn.commit();
                }
                return obj("operation",op,"affected",n,"dry_run",false);
            } catch(Exception ex) {
                if(tx) conn.rollback();
                throw ex;
            }
        }
    }
}
