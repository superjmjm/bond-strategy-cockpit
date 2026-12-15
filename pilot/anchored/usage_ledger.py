"""Private per-request accounting for anchored readers. No document text or API IDs."""
import hashlib
import io
import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path

CN = timezone(timedelta(hours=8))
RATES = {"gpt-6.2-sol": 1, "gpt-6.3-astra": 4}
PRICE_VERSION = "standard-30m-2026-12-15"


def cost(row):
    """USD, Standard short-context only. Reasoning is included in completion."""
    factor = RATES.get(row["model"])
    p, c, w, o = (row[k] for k in ("input", "cached", "written", "output"))
    if not factor or row["tier"] not in (None, "default", "standard", "auto"):
        return None
    if not all(type(x) is int and x >= 0 for x in (p, c, w, o)):
        return None
    if p > 200000 or c + w > p:
        return None
    return factor * (20 * (p-c-w) + c + 25*w + 100*o) / 10000000


def ledger_path():
    return Path(os.environ["RUNNER_TEMP"]) / "private-reading-usage.jsonl"


def append(row):
    with ledger_path().open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


@contextmanager
def observe(model, effort, stage, payload, schema, image_count, retries):
    state = {}
    start = time.monotonic()
    error = None
    try:
        yield state
    except BaseException as exc:
        error = type(exc).__name__
        raise
    finally:
        elapsed = time.monotonic() - start
        try:
            response = state.get("response")
            raw = getattr(response, "usage", None)
            usage = raw.model_dump() if raw else {}
            details = usage.get("prompt_tokens_details") or {}
            out = usage.get("completion_tokens_details") or {}
            choices = getattr(response, "choices", None)
            finish = choices[0].finish_reason if choices else None
            status = error or "ok"
            if choices and finish != "stop":
                status = "incomplete"
            elif choices and getattr(choices[0].message, "refusal", None):
                status = "refusal"
            elif choices and not error:
                from jsonschema import validate, ValidationError
                try:
                    validate(json.loads(choices[0].message.content), schema)
                except ValidationError:
                    status = "schema_error"
            meta = payload.get("report") or {}
            identity = payload.get("paragraphs", payload)
            fingerprint = hashlib.sha256(json.dumps(
                identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            row = dict(event_id=uuid.uuid4().hex, at=datetime.now(CN).isoformat(),
                       project=os.environ["READING_LEDGER"], stage=stage,
                       broker=meta.get("broker"), report_date=meta.get("report_date"),
                       week=payload.get("week"), fingerprint=fingerprint,
                       pages=max((p.get("page", 0) for p in payload.get("paragraphs", [])), default=None),
                       image_count=image_count, requested=model, effort=effort,
                       model=getattr(response, "model", None) or model,
                       tier=getattr(response, "service_tier", None),
                       retry_limit=retries, retries=None, seconds=round(elapsed, 3),
                       status=status, finish=finish, input=usage.get("prompt_tokens"),
                       cached=details.get("cached_tokens"), written=details.get("cache_write_tokens"),
                       output=usage.get("completion_tokens"), reasoning=out.get("reasoning_tokens"),
                       pricing=PRICE_VERSION)
            row["estimated_usd"] = cost(row)
            append(row)
        except Exception:
            print("::warning::Private reading usage record unavailable", file=sys.stderr)


def summarize(rows):
    amounts = [r["estimated_usd"] for r in rows if r["estimated_usd"] is not None]
    return dict(requests=len(rows), unknown=len(rows)-len(amounts),
                failures=sum(r["status"] != "ok" for r in rows),
                seconds=round(sum(r["seconds"] for r in rows), 3),
                known_usd=round(sum(amounts), 7))


def upload(files, name, data, media_factory):
    # Check owner and permissions before writing any ledger bytes.
    meta = files.create(body={"name": name, "mimeType": "application/json"},
                        fields="id,ownedByMe,shared").execute()
    if meta.get("ownedByMe") is not True or meta.get("shared") is not False:
        raise RuntimeError("Unsafe ledger destination")
    body = json.dumps(data, ensure_ascii=False, indent=2).encode()
    media = media_factory(io.BytesIO(body), mimetype="application/json")
    result = files.update(fileId=meta["id"], media_body=media,
                          fields="md5Checksum,shared,ownedByMe").execute(num_retries=2)
    if (result.get("md5Checksum") != hashlib.md5(body).hexdigest()
            or result.get("shared") is not False or not result.get("ownedByMe")):
        raise RuntimeError("Ledger verification failed")


def flush():
    path = ledger_path()
    if not path.is_file() or not path.stat().st_size:
        return
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    from scripts.report_io import drive_service
    from googleapiclient.http import MediaIoBaseUpload
    env = os.environ
    data = dict(version=1, run=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"],
                job=env["GITHUB_JOB"], commit=env["GITHUB_SHA"], summary=summarize(rows), rows=rows)
    name = "reading-usage-{}-{}-{}-{}-{}.json".format(
        rows[0]["project"], rows[0]["at"][:10], data["run"], data["attempt"], data["job"])
    upload(drive_service().files(), name, data, MediaIoBaseUpload)
    print("Private reading usage verified")


def monthly(paths):
    groups, seen = {}, set()
    for path in paths:
        for row in json.loads(Path(path).read_bytes())["rows"]:
            if row["event_id"] in seen:
                continue
            seen.add(row["event_id"])
            key = (row["at"][:7], row["project"], row["stage"], row["model"])
            groups.setdefault(key, []).append(row)
    return [dict(month=k[0], project=k[1], stage=k[2], model=k[3], **summarize(v))
            for k, v in sorted(groups.items())]


if __name__ == "__main__":
    if sys.argv[1:] == ["--flush"]:
        try:
            flush()
        except Exception as exc:
            print("::warning::Private usage upload failed (" + type(exc).__name__ + ")")
            sys.exit(1)
    else:
        print(json.dumps(monthly(sys.argv[1:]), indent=2))
