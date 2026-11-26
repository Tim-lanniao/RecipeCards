"""从已保存的关键帧拼一幅带视频时间的动作参考图。"""

import base64
import io

from PIL import Image, ImageDraw, ImageOps

from .asr import stamp
from .common import read_json


def contact_sheet(job, width=798, height=450):
    path = job / "frames.json"
    if not path.is_file():
        return None
    keys = read_json(path)["keyframes"]
    keys = [k for k in keys if (job / k["file"]).is_file()]
    if not keys:
        return None
    count = min(8, len(keys))
    indices = [round(i * (len(keys) - 1) / max(1, count - 1)) for i in range(count)]
    cols = min(4, count)
    rows = (count + cols - 1) // cols
    w, h = width // cols, height // rows
    image = Image.new("RGB", (width, height), "#181818")
    draw = ImageDraw.Draw(image)
    for pos, index in enumerate(indices):
        info = keys[index]
        x, y = (pos % cols) * w, (pos // cols) * h
        with Image.open(job / info["file"]) as frame:
            tile = ImageOps.contain(frame.convert("RGB"), (w, h - 17))
        image.paste(tile, (x + (w - tile.width) // 2, y))
        draw.text((x + 3, y + h - 15), stamp(info["time"]), fill="white")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=88)
    (job / "contact.jpg").write_bytes(buf.getvalue())
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
