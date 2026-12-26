"""Exercise the registered server via a temporary Codex app-server thread, without a model turn."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "shared"))
import codex_client

SERVER = "browser-mcp"
TOOLS = {"health_check", "list_books", "get_toc", "list_docs", "search_docs", "get_doc"}


class Yuque:
    def __init__(self, client):
        self.client = client

    def call(self, tool, **args):
        tool = "yuque_" + tool
        result = self.client.call(SERVER, tool, **args)
        if result.get("isError"):
            try:
                code = json.loads(result["content"][0]["text"])["error"]
            except (KeyError, IndexError, ValueError, TypeError):
                code = "tool_error"
            raise SystemExit(tool + " failed: " + str(code))
        data = json.loads(result["content"][0]["text"])
        print(f"{tool} ok")
        return data


@contextmanager
def codex():
    servers = codex_client.registrations()
    if "yuque" in servers or servers.get(SERVER, {}).get("args"):
        raise SystemExit("Expected unified browser-mcp STDIO registration")
    with codex_client.session(ROOT, servers, {SERVER: ROOT / "run.sh"}) as client:
        client.check_server(SERVER, {"yuque_" + name for name in TOOLS})
        yield Yuque(client)


def verify(client, book_name, query):
    if client.call("health_check").get("logged_in") is not True:
        raise SystemExit("Login check failed")
    books = []
    offset = 0
    while offset is not None:
        page = client.call("list_books", offset=offset)
        books.extend(page["books"])
        offset = page["next_offset"]
    print("books:", len(books), "groups:", page["groups"])
    if not book_name:
        return
    options = [b for b in books if b["name"] == book_name]
    if len(options) != 1:
        raise SystemExit("Choose one unique personal book name")
    book = options[0]["id"]
    toc = client.call("get_toc", book_id=book, limit=100)
    docs = client.call("list_docs", book_id=book, limit=100)
    nodes = {(n["doc_id"], n["slug"]) for n in toc["nodes"] if n["type"] == "DOC"}
    records = {(d["id"], d["slug"]) for d in docs["docs"]}
    print("toc docs:", len(nodes), "listed:", len(records), "matched:", len(nodes & records))
    print("list total:", docs["total"], "source:", docs.get("total_source"), "complete:", docs["complete"])
    if nodes != records or len(records) != len(docs["docs"]):
        raise SystemExit("Document and TOC identifiers differ")
    if not docs["complete"] or docs["next_offset"] is not None or toc["next_offset"] is not None:
        raise SystemExit("Choose a small book with a verifiable document count and a single page")
    if len(records) != docs["total"] or len(records) != options[0]["items_count"]:
        raise SystemExit("Book and document counts differ")
    hits = client.call("search_docs", book_id=book, q=query)["hits"]
    match = next((d for d in hits if (d["id"],d["slug"]) in nodes & records), None)
    if not match:
        raise SystemExit("No search hit matched the first 100 entries of both lists")
    doc = client.call("get_doc", book_id=book, slug=match["slug"], doc_id=match["id"])
    if doc["title"] != match["title"] or doc["id"] != match["id"] or doc["slug"] != match["slug"]:
        raise SystemExit("Document mismatch")
    print("hits:", len(hits), "text chars:", doc["available"], "cards:", doc["cards"])
    if not doc["text"].strip():
        raise SystemExit("Empty document. Choose a search hit with readable content")
    return book, doc


def verify_dual(book_name, query):
    with codex() as first:
        with codex() as second:
            if (first.client.thread == second.client.thread
                    or first.client.proc.pid == second.client.proc.pid):
                raise SystemExit("Expected independent Codex sessions")
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda c: c.call("health_check"), [first, second]))
            if not all(d.get("logged_in") is True for d in results):
                raise SystemExit("One or more login checks failed")
            sample = verify(first, book_name, query)
            if sample:
                book, doc = sample
                other = second.call("get_doc", book_id=book, doc_id=doc["id"], slug=doc["slug"])
                if other != doc:
                    raise SystemExit("Different document results between sessions")
        if first.call("health_check").get("logged_in") is not True:
            raise SystemExit("Remaining session lost connection")
    print("Independent Codex clients completed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--book")
    parser.add_argument("--query")
    parser.add_argument("--dual", action="store_true")
    args = parser.parse_args()
    if bool(args.book) != bool(args.query):
        parser.error("Supply --book and --query together")
    if args.dual:
        verify_dual(args.book, args.query)
    else:
        with codex() as instance:
            verify(instance, args.book, args.query)
