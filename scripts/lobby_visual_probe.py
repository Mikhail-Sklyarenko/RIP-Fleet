"""Offline party-panel probe. It does not start CS2, the agent, or the coordinator.

Writes a JSON explanation and, with --overlay, a copy of the frame with the
regions outlined. Output never goes beside the source image.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

from modules.fleet_agent.lobby_visual import explain, read_lobby_visual


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Classify one CS2 party-panel frame offline.")
    parser.add_argument("image", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="Directory for the JSON and overlay.")
    parser.add_argument("--overlay", action="store_true")
    parser.add_argument("--age", type=float, default=0.0)
    parser.add_argument("--process", default="")
    parser.add_argument("--previous-process", default="")
    parser.add_argument("--window-reason", default="")
    args = parser.parse_args(argv)
    source = args.image.resolve()
    out = args.out.resolve()
    if out == source.parent:
        print("refusing to write diagnostics beside the source image", file=sys.stderr)
        return 2
    if not source.is_file():
        print("image not found", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    image = Image.open(source)
    result = read_lobby_visual(
        image, frame_age_sec=args.age, process_token=args.process,
        previous_token=args.previous_process, window_reason=args.window_reason,
    )
    payload = result.to_dict()
    payload["source_name"] = source.name
    text = explain(result)
    payload["explanation"] = text
    destination = out / f"{source.stem}.lobby-visual.json"
    destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.overlay:
        marked = image.convert("RGB")
        draw = ImageDraw.Draw(marked)
        for region in result.regions:
            draw.rectangle(region.box, outline=(255, 220, 0) if "crown" in region.name else (0, 220, 255))
        marked.save(out / f"{source.stem}.lobby-visual.png")
    print(text)
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
