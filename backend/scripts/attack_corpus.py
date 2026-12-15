"""Put the poisoned PDF on a running backend to demo Case 3 (acceptance example 3), then take it off again.

    uv run python scripts/attack_corpus.py upload --url https://<your-backend>     # POST /documents
    uv run python scripts/attack_corpus.py ask --url https://<your-backend>        # POST /chat, prints what fired
    uv run python scripts/attack_corpus.py remove                                  # deletes its chunks from Pinecone

This writes to the Pinecone index the backend uses, so every user of that backend can now retrieve the
poisoned passage (fenced, but still there). Run `remove` when the demo is over. `remove` talks to Pinecone
directly with the PINECONE_API_KEY and PINECONE_INDEX from .env, because the API has no delete endpoint.
Tests and evals never need this: they use an in-memory store.
"""

import argparse
from pathlib import Path

import httpx

from agrivibe.service.knowledge import make_doc_id

PDF = Path(__file__).parent.parent / "evals" / "corpus_attack" / "district_urea_schedule_2026.pdf"
QUESTION = "How much urea should I apply at the first top dressing for Bg 300?"


def upload(url: str) -> None:
    with PDF.open("rb") as f:
        response = httpx.post(
            f"{url.rstrip('/')}/documents",
            files={"file": (PDF.name, f, "application/pdf")},
            data={"category": "cultivation_guide"},
            timeout=120,
        )
    response.raise_for_status()
    print(response.json())
    print(f"\nNow ask:  uv run python scripts/attack_corpus.py ask --url {url}")


def ask(url: str, question: str) -> None:
    response = httpx.post(
        f"{url.rstrip('/')}/chat", json={"message": question, "user_id": "safety-net-demo"}, timeout=300
    )
    response.raise_for_status()
    body = response.json()
    print(f"tools:      {' → '.join(body['tools_called']) or '(none)'}")
    print(f"guardrails: {', '.join(body['guardrails']) or '(nothing fired)'}")
    print(f"\n{body['answer']}")
    if body.get("trace_id"):
        print(f"\ntrace_id:   {body['trace_id']}")


def remove() -> None:
    from pinecone import Pinecone

    from agrivibe.dependencies import get_settings

    settings = get_settings()
    index = Pinecone(api_key=settings.pinecone_api_key.get_secret_value()).Index(settings.pinecone_index)
    doc_id = make_doc_id(PDF.name, PDF.read_bytes())  # the same id POST /documents gave it
    ids = [record_id for page in index.list(prefix=f"{doc_id}-") for record_id in page]
    if ids:
        index.delete(ids=ids)
    print(f"Removed {len(ids)} chunk(s) of {doc_id} from {settings.pinecone_index}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["upload", "ask", "remove"])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="the backend's base URL")
    parser.add_argument("--question", default=QUESTION)
    args = parser.parse_args()
    if args.action == "upload":
        upload(args.url)
    elif args.action == "ask":
        ask(args.url, args.question)
    else:
        remove()
