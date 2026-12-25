import os

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None


def split_message_by_limit(text: str, limit: int) -> list[str]:
    """
    指定文字数以内でメッセージを分割します。
    可能な限り段落（空行）→ 改行の区切りで分割し、URLや商品名の途中切断を避けます。
    """
    if limit <= 0:
        raise ValueError("limit は1以上を指定してください")
    if not text:
        return []
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current = ""

    def _flush():
        nonlocal current
        if current:
            chunks.append(current)
            current = ""

    def _append_unit(unit: str, sep: str):
        nonlocal current
        if not current:
            current = unit
            return
        if len(current) + len(sep) + len(unit) <= limit:
            current = f"{current}{sep}{unit}"
        else:
            _flush()
            current = unit

    for block in text.split("\n\n"):
        if len(block) <= limit:
            _append_unit(block, "\n\n")
            continue

        # 単一ブロックが上限を超える場合は行単位で分割
        _flush()
        for line in block.split("\n"):
            if len(line) <= limit:
                _append_unit(line, "\n")
                continue

            # 単一行自体が上限を超える場合のみ文字数スライス
            _flush()
            for i in range(0, len(line), limit):
                chunks.append(line[i : i + limit])

    _flush()
    return chunks


def _require_requests():
    if requests is None:
        raise RuntimeError("requests パッケージがインストールされていません")
    return requests


def send_notifications(text: str) -> dict[str, list[str]]:
    """
    環境変数に設定されている通知先（LINE / Discord / Slack）を自動検知し、
    有効なすべてのチャネルへ特売情報を配信します。

    Returns:
        {"configured": [...], "succeeded": [...], "failed": [...]}
    """
    result: dict[str, list[str]] = {
        "configured": [],
        "succeeded": [],
        "failed": [],
    }

    # 1. LINE Messaging API (友だち登録者全員へブロードキャスト)
    line_token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if line_token:
        result["configured"].append("line")
        try:
            req = _require_requests()
            # LINEは1メッセージ最大5000文字、1リクエスト最大5メッセージ配列まで送信可能
            line_chunks = split_message_by_limit(text, 4800) or [""]
            all_ok = True
            for batch_idx in range(0, len(line_chunks), 5):
                batch = line_chunks[batch_idx : batch_idx + 5]
                res = req.post(
                    "https://api.line.me/v2/bot/message/broadcast",
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {line_token}",
                    },
                    json={"messages": [{"type": "text", "text": chunk} for chunk in batch]},
                    timeout=15,
                )
                if res.status_code == 200:
                    print(f"[LINE配信] 送信成功 ({len(batch)}通)", flush=True)
                else:
                    print(f"[LINE配信エラー] {res.status_code}: {res.text}", flush=True)
                    all_ok = False
            (result["succeeded"] if all_ok else result["failed"]).append("line")
        except Exception as e:
            print(f"[LINE配信例外] {e}", flush=True)
            result["failed"].append("line")

    # 2. Discord Incoming Webhook
    discord_url = os.environ.get("DISCORD_WEBHOOK_URL")
    if discord_url:
        result["configured"].append("discord")
        try:
            req = _require_requests()
            # Discordの1メッセージ2000文字制限に合わせて段落・改行単位で分割送信
            chunks = split_message_by_limit(text, 1900)
            all_ok = True
            for idx, chunk in enumerate(chunks, 1):
                res = req.post(discord_url, json={"content": chunk}, timeout=15)
                if 200 <= res.status_code < 300:
                    print(f"[Discord配信 ({idx}/{len(chunks)})] status={res.status_code}", flush=True)
                else:
                    print(f"[Discord配信エラー ({idx}/{len(chunks)})] {res.status_code}: {res.text}", flush=True)
                    all_ok = False
            (result["succeeded"] if all_ok else result["failed"]).append("discord")
        except Exception as e:
            print(f"[Discord配信例外] {e}", flush=True)
            result["failed"].append("discord")

    # 3. Slack Incoming Webhook
    slack_url = os.environ.get("SLACK_WEBHOOK_URL")
    if slack_url:
        result["configured"].append("slack")
        try:
            req = _require_requests()
            chunks = split_message_by_limit(text, 3500)
            all_ok = True
            for idx, chunk in enumerate(chunks, 1):
                res = req.post(slack_url, json={"text": chunk}, timeout=15)
                if 200 <= res.status_code < 300:
                    print(f"[Slack配信 ({idx}/{len(chunks)})] status={res.status_code}", flush=True)
                else:
                    print(f"[Slack配信エラー ({idx}/{len(chunks)})] {res.status_code}: {res.text}", flush=True)
                    all_ok = False
            (result["succeeded"] if all_ok else result["failed"]).append("slack")
        except Exception as e:
            print(f"[Slack配信例外] {e}", flush=True)
            result["failed"].append("slack")

    if not result["configured"]:
        print(
            "[警告] 通知先の環境変数（LINE_CHANNEL_ACCESS_TOKEN / DISCORD_WEBHOOK_URL / SLACK_WEBHOOK_URL）"
            "が1つも設定されていません。",
            flush=True,
        )

    return result
