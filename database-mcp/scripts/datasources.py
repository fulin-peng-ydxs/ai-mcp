"""Local profile management. No connections, shell evaluation or credentials in arguments."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ENGINES = ("dm", "redis", "taos")


def require(cond, message):
    if not cond:
        raise SystemExit(message)


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "Duplicate field")
    return data


def identifier(value):
    require(isinstance(value,str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}",value), "Invalid ID")
    return value


def load(path):
    require(not path.is_symlink() and not path.stat().st_mode & 0o077 and path.stat().st_uid==os.getuid(),
            "Expected a private file")
    return json.loads(path.read_text(), object_pairs_hook=unique)


def save(path, data, previous=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.parent.is_symlink() and not path.parent.parent.is_symlink(), "Do not use symlinks")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w",delete=False) as out:
        temp=Path(out.name)
        json.dump(data,out,ensure_ascii=False,indent=2)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    try:
        if previous is None:
            os.link(temp,path)
        else:
            require(load(path)==previous, "Concurrent update")
            os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def paths(kind,name):
    return tuple(ROOT/area/kind/(identifier(name)+".json") for area in ("config","secrets"))


def validate(kind,name,profile,secret):
    require(set(profile)=={"id","enabled","connection","policy"} and name==profile["id"],"Unexpected profile fields")
    require(type(profile["enabled"]) is bool,"Invalid enabled flag")
    c=profile["connection"]
    basic={"host","port"}
    fields={"dm":{"schema","username","driver"},"taos":{"database","username"},"redis":{"database"}}[kind]
    require(basic|fields <= set(c) <= basic|fields|{"username"}, "Missing or unexpected connection field")
    require(type(c["port"]) is int and 0<c["port"]<65536 and re.fullmatch(r"[A-Za-z0-9_.-]+",c["host"]), "Invalid endpoint")
    if kind=="redis":
        require(type(c["database"]) is int and 0<=c["database"]<=65535,"Invalid Redis DB")
    else:
        require(bool(c["username"]) and bool(c["schema" if kind=="dm" else "database"]), "Missing database or user")
    if kind=="dm":
        version=c["driver"]
        require(re.fullmatch(r"[0-9]+(\.[0-9]+)+",version),"Invalid driver version")
        jar=Path.home()/".m2/repository/com/dm/dm8-jdbc"/version/("dm8-jdbc-"+version+".jar")
        require(jar.is_file(),"DM driver missing")
    require(set(secret)=={"password"} and isinstance(secret["password"],str) and
            (kind=="redis" or secret["password"]),"Invalid password record")
    pol=profile["policy"]
    require(set(pol)<={"writable","queries","writes","forbidden","maxQueryRows","maxAffectedRows","requireWhere","tools","commands"},"Unknown policy field")
    for key in ("writable","requireWhere"):
        require(type(pol.get(key,False)) is bool,"Invalid policy flag")
    for key in ("maxQueryRows","maxAffectedRows"):
        v=pol.get(key,1000)
        require(type(v) is int and 1<=v<=100000,"Invalid limit")
    for key in ("queries","writes","forbidden","tools","commands"):
        v=pol.get(key,[])
        require(isinstance(v,list) and all(isinstance(x,str) and x for x in v),"Expected string list")
    if pol.get("writable"):
        require(pol.get("writes"),"Missing write operation list")


def main():
    os.umask(0o077)
    cli=argparse.ArgumentParser()
    actions=cli.add_subparsers(dest="action",required=True)
    actions.add_parser("check")
    actions.add_parser("list")
    add=actions.add_parser("add")
    bind=actions.add_parser("bind")
    for cmd in (add,bind):
        cmd.add_argument("engine",choices=ENGINES)
        cmd.add_argument("source",type=identifier)
    bind.add_argument("project",type=identifier)
    bind.add_argument("directory",type=Path)
    args=cli.parse_args()
    if args.action in ("check","list"):
        available=set()
        for kind in ENGINES:
            for p in sorted((ROOT/"config"/kind).glob("*.json")):
                name=identifier(p.stem)
                cfg=load(p)
                if args.action=="check":
                    validate(kind,name,cfg,load(paths(kind,name)[1]))
                available.add((kind,name))
                print(kind,name,"enabled" if cfg["enabled"] else "disabled",
                      "write-by-policy" if cfg["policy"].get("writable") else "read-only")
        for path in sorted((ROOT/"config/projects").glob("*.json")):
            project=load(path)
            for engine,ids in project["sources"].items():
                require(engine in ENGINES and all((engine,v) in available for v in ids),
                        "Invalid project binding: "+path.stem)
                if args.action=="list":
                    print("project",identifier(path.stem),engine,",".join(ids))
        return
    path,private=paths(args.engine,args.source)
    if args.action=="add":
        data=json.load(sys.stdin,object_pairs_hook=unique)
        require(set(data)=={"connection","password"},"Pass connection and password on stdin")
        secret={"password":data["password"]}
        cfg=dict(id=args.source,enabled=True,connection=data["connection"],
                 policy=dict(writable=False,queries=["SELECT","WITH"],writes=[],
                             maxQueryRows=1000,maxAffectedRows=1000,requireWhere=True))
        validate(args.engine,args.source,cfg,secret)
        require(not path.exists() and not private.exists(),"Source already exists")
        save(private,secret)
        try:
            save(path,cfg)
        except BaseException:
            if private.exists() and load(private)==secret:
                private.unlink()
            raise
        print("Added read-only",args.engine,args.source)
        return
    validate(args.engine,args.source,load(path),load(private))
    directory=args.directory.resolve(strict=True)
    require(directory.is_dir() and directory!=Path.home(),"Invalid root")
    p=ROOT/"config/projects"/(args.project+".json")
    previous=load(p) if p.exists() else None
    data=json.loads(json.dumps(previous)) if previous else dict(root=str(directory),sources={})
    require(data["root"]==str(directory),"Project binding conflict")
    items=data["sources"].setdefault(args.engine,[])
    if args.source not in items:
        items.append(args.source)
        save(p,data,previous)
    print("Bound",args.project,args.engine,args.source)


if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,KeyError,TypeError):
        raise SystemExit("Invalid private configuration or file error") from None
