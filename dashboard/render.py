import base64
import json
import os

HERE = os.path.dirname(__file__)


def render(payload, out_path):
    with open(os.path.join(HERE, "template.html")) as f:
        tpl = f.read()
    with open(os.path.join(HERE, "figtree.woff2"), "rb") as f:  # Figtree, SIL Open Font License
        font = base64.b64encode(f.read()).decode()
    data = json.dumps(payload, separators=(",", ":"), default=str).replace("</", "<\\/")
    title = "Fitness — preview (mock data)" if payload["meta"].get("mock") else "Fitness Dashboard"
    html = tpl.replace("__FONT__", font).replace("__TITLE__", title).replace("__DATA_JSON__", data)
    with open(out_path, "w") as f:
        f.write(html)
