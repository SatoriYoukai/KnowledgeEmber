"""Record a real response from the server started through the KE launcher."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    url = urlparse(args.url)
    if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
        parser.error("Use the loopback URL displayed by the KE launcher.")
    origin = f"http://127.0.0.1:{url.port}"
    prompt = "请用两句话说明，在断网时如何从移动硬盘查阅已经保存的说明书。"
    content = prompt
    fixture = None
    if args.image:
        prompt = "请读出图片中的通知，说明集合日期、时间、地点，以及右下方两种图形的形状和颜色。"
        data = args.image.read_bytes()
        fixture = {"file": args.image.name, "sha256": hashlib.sha256(data).hexdigest()}
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(data).decode("ascii")}},
        ]
    body = {
        "model": args.profile,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0,
        "seed": 42,
        "max_tokens": 512,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    opener = build_opener(ProxyHandler({}))
    with opener.open(origin + "/health", timeout=10) as response:
        health = json.load(response)
    with opener.open(origin + "/v1/models", timeout=10) as response:
        models = json.load(response)
    if len(models["data"]) != 1:
        raise ValueError("Acceptance expects the launcher's single-model server.")
    body["model"] = models["data"][0]["id"]
    request = Request(origin + "/v1/chat/completions",
                      data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    started = time.perf_counter()
    with opener.open(request, timeout=900) as response:
        result = json.load(response)
    elapsed = time.perf_counter() - started
    choice = result["choices"][0]
    answer = choice["message"].get("content") or ""
    evidence = {
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "url": origin,
        "profile": args.profile,
        "health": health,
        "models": models,
        "prompt": prompt,
        "fixture": fixture,
        "elapsed_seconds": elapsed,
        "response": result,
        "complete_response": bool(answer.strip()) and choice.get("finish_reason") == "stop",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(answer)
    print(f"Elapsed {elapsed:.2f} seconds. Evidence {args.output}")
    return 0 if evidence["complete_response"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
