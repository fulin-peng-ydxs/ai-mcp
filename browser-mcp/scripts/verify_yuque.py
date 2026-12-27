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
TOOLS = {
    "health_check", "list_books", "get_toc", "list_docs", "search_docs",
    "get_doc", "update_doc", "create_doc", "create_directory", "move_doc",
    "rename_doc", "copy_doc", "delete_doc", "restore_doc", "list_groups",
    "create_group", "rename_group", "sort_group", "delete_group", "create_book",
    "rename_book", "move_book", "delete_book", "rename_directory", "move_directory",
    "sort_directory", "delete_directory", "move_doc_to_book", "copy_doc_to_book", "list_doc_versions",
    "get_doc_version", "diff_doc_versions", "rollback_doc",
}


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


def collect(client, tool, key, **args):
    """Read all MCP pages, rejecting inconsistent snapshots and non-advancing cursors."""
    records = []
    first = None
    while True:
        page = client.call(tool, offset=len(records), limit=100, **args)
        if first is None:
            first = page
        if page["offset"] != len(records) or any(
                page.get(k) != first.get(k) for k in ("available", "total", "total_source", "reported_total",
                                                      "reported_source", "duplicate_count", "complete")):
            raise ValueError("List changed during pagination")
        records.extend(page[key])
        if page["next_offset"] is None:
            if len(records) != first["available"]:
                raise ValueError("Incomplete pagination")
            return records, first
        if not page[key] or page["next_offset"] != len(records) or len(records) >= first["available"]:
            raise ValueError("Invalid pagination cursor")


def shelf(client):
    books, page = collect(client, "list_books", "books")
    if len({b["id"] for b in books}) != len(books):
        raise ValueError("Duplicate book IDs")
    print("books:", len(books), "groups:", page["groups"])
    return books


def count_book(client, book):
    docs, page = collect(client, "list_docs", "docs", book_id=book["id"])
    records = {(d["id"], d["slug"]) for d in docs}
    ids = {d["id"] for d in docs}
    if (page.get("total_source") != "docs" or len(ids) != len(docs) or len(ids) != page["total"]
            or page["complete"] != (len(ids) == page["reported_total"] and page["duplicate_count"] == 0)):
        raise ValueError("Unexpected document count or duplicate IDs")
    nodes, _ = collect(client, "get_toc", "nodes", book_id=book["id"])
    catalog = {(n["doc_id"], n["slug"]) for n in nodes if n["type"] == "DOC"}
    print("listed:", len(ids), "reported:", page["reported_total"], page["reported_source"],
          "shelf:", book.get("items_count"), "complete:", page["complete"],
          "duplicates:", page["duplicate_count"], "list only:", len(records - catalog),
          "toc only:", len(catalog - records))
    return records, catalog, page


def inventory(client):
    books = shelf(client)
    seen = set()
    repeated = unconfirmed = shelf_diff = toc_diff = empty = 0
    for index, book in enumerate(books, 1):
        print("book", index, "id", book["id"])
        records, catalog, page = count_book(client, book)
        ids = {doc_id for doc_id, _ in records}
        repeated += len(seen & ids)
        seen.update(ids)
        empty += not ids
        unconfirmed += not page["complete"]
        shelf_diff += book.get("items_count") != len(ids)
        toc_diff += catalog != records
    if {b["id"] for b in shelf(client)} != {b["id"] for b in books}:
        raise ValueError("Book list changed during inventory")
    summary = dict(books=len(books), documents=len(seen), empty_lists=empty, repeated_ids=repeated,
                   unconfirmed=unconfirmed, shelf_differences=shelf_diff, toc_differences=toc_diff)
    print("inventory:", json.dumps(summary))
    return summary


def verify(client, book_name, query):
    if client.call("health_check").get("logged_in") is not True:
        raise SystemExit("Login check failed")
    books = shelf(client)
    if not book_name:
        return
    options = [b for b in books if b["name"] == book_name]
    if len(options) != 1:
        raise SystemExit("Choose one unique personal book name")
    book = options[0]["id"]
    records, nodes, _ = count_book(client, options[0])
    hits = client.call("search_docs", book_id=book, q=query)["hits"]
    match = next((d for d in hits if (d["id"],d["slug"]) in nodes & records), None)
    if not match:
        raise SystemExit("No search hit matched both lists")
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
    parser.add_argument("--inventory", action="store_true", help="Count visible documents in all personal books")
    args = parser.parse_args()
    if bool(args.book) != bool(args.query):
        parser.error("Supply --book and --query together")
    if args.inventory and (args.book or args.dual):
        parser.error("Use --inventory alone")
    if args.inventory:
        with codex() as instance:
            inventory(instance)
    elif args.dual:
        verify_dual(args.book, args.query)
    else:
        with codex() as instance:
            verify(instance, args.book, args.query)
