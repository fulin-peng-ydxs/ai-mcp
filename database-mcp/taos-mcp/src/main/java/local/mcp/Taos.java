package local.mcp;

import com.fasterxml.jackson.databind.JsonNode;
import java.sql.*;
import java.util.*;
import java.util.regex.Pattern;

public final class Taos extends JdbcService {
    Taos() {
        super("taos");
        tool("list_stables","List TDengine supertables.",false,"limit?:integer");
    }
    public static void main(String[] args) throws Exception { new Taos().serve(args); }
    Connection open(Source s) throws Exception {
        Class.forName("com.taosdata.jdbc.rs.RestfulDriver");
        String db=identifier(text(s.connection,"database"));
        String url="jdbc:TAOS-RS://"+s.host()+":"+s.port()+"/"+db;
        return DriverManager.getConnection(url,text(s.connection,"username"),s.password());
    }
    @Override Object invoke(Source s,String name,JsonNode args) throws Exception {
        if(name.equals("health_check")) {
            try(Connection c=open(s)) {
                List<com.fasterxml.jackson.databind.node.ObjectNode> result=select(c,healthSql(),1);
                check(!result.isEmpty() && text(s.connection,"database").equalsIgnoreCase(
                    result.get(0).elements().next().asText()),"wrong_database");
                return obj("connected",true,"writable",s.writable);
            }
        }
        return super.invoke(s,name,args);
    }
    boolean transactional() { return false; }
    String healthSql() { return "SELECT DATABASE()"; }
    String limited(String sql,int limit) {
        return Pattern.compile("(?i)\\bLIMIT\\b").matcher(sql).find()?sql:sql+" LIMIT "+limit;
    }
    Object metadata(Connection conn,Source s,String name,JsonNode args,int limit) throws Exception {
        if(name.equals("describe_table")) return select(conn,"DESCRIBE "+identifier(text(args,"table")),limit);
        boolean stable=name.equals("list_stables");
        List<Object> list=new ArrayList<>();
        try(Statement stmt=conn.createStatement(); ResultSet rs=stmt.executeQuery(stable?"SHOW STABLES":"SHOW TABLES")) {
            while(list.size()<limit && rs.next()) list.add(obj("name",rs.getString(1),"type",stable?"STABLE":"TABLE"));
        }
        return list;
    }
}
