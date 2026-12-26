package local.mcp;

import com.fasterxml.jackson.databind.JsonNode;
import java.net.*;
import java.nio.file.*;
import java.sql.*;
import java.util.*;

public final class Dm extends JdbcService {
    private final Map<String,Driver> drivers=new HashMap<>();
    Dm() { super("dm"); }
    public static void main(String[] args) throws Exception { new Dm().serve(args); }

    // Both driver versions use the same class name. Never rely on DriverManager selection.
    private synchronized Driver driver(String version) throws Exception {
        check(version.matches("[0-9]+(\\.[0-9]+)+"),"invalid_driver");
        if(!drivers.containsKey(version)) {
            Path jar=Paths.get(System.getProperty("user.home"),".m2/repository/com/dm/dm8-jdbc",
                version,"dm8-jdbc-"+version+".jar");
            check(Files.isRegularFile(jar),"missing_driver");
            URLClassLoader loader=new URLClassLoader(new URL[]{jar.toUri().toURL()},Dm.class.getClassLoader());
            drivers.put(version,(Driver)Class.forName("dm.jdbc.driver.DmDriver",true,loader).newInstance());
        }
        return drivers.get(version);
    }
    Connection open(Source s) throws Exception {
        String schema=identifier(text(s.connection,"schema")).toUpperCase(Locale.ROOT);
        Properties props=new Properties();
        props.setProperty("user",text(s.connection,"username"));
        props.setProperty("password",s.password());
        props.setProperty("connectTimeout","5000");
        props.setProperty("socketTimeout","18000");
        Connection conn=driver(text(s.connection,"driver")).connect("jdbc:dm://"+s.host()+":"+s.port(),props);
        try(Statement st=conn.createStatement()) {
            st.execute("SET SCHEMA "+schema);
            return conn;
        } catch(Exception ex) {
            conn.close();
            throw ex;
        }
    }
    String healthSql() { return "SELECT 1 AS MCP_OK FROM DUAL"; }
    boolean transactional() { return true; }
    String limited(String sql,int limit) { return "SELECT * FROM ("+sql+") WHERE ROWNUM <= "+limit; }
    Object metadata(Connection conn,Source s,String name,JsonNode args,int limit) throws Exception {
        String schema=identifier(text(s.connection,"schema")).toUpperCase(Locale.ROOT);
        DatabaseMetaData meta=conn.getMetaData();
        List<Object> out=new ArrayList<>();
        if(name.equals("list_tables")) {
            try(ResultSet rs=meta.getTables(null,schema,"%",new String[]{"TABLE","VIEW"})) {
                while(out.size()<limit && rs.next()) if(schema.equalsIgnoreCase(rs.getString("TABLE_SCHEM")))
                    out.add(obj("name",rs.getString("TABLE_NAME"),"type",rs.getString("TABLE_TYPE")));
            }
        } else {
            String table=text(args,"table").toUpperCase(Locale.ROOT);
            check(table.length()<=128 && !table.contains("%"),"invalid_table");
            try(ResultSet rs=meta.getColumns(null,schema,table,"%")) {
                while(out.size()<limit && rs.next()) {
                    if(!schema.equalsIgnoreCase(rs.getString("TABLE_SCHEM")) || !table.equalsIgnoreCase(rs.getString("TABLE_NAME"))) continue;
                    out.add(obj("name",rs.getString("COLUMN_NAME"),"type",rs.getString("TYPE_NAME"),
                        "size",rs.getInt("COLUMN_SIZE"),"nullable",rs.getInt("NULLABLE")==DatabaseMetaData.columnNullable,
                        "remarks",rs.getString("REMARKS")));
                }
            }
        }
        return out;
    }
}
