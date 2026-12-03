"""Create an original silent teaching video for a first private workflow test."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reel_skill_factory.core import run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".local-state" / "sample-video.mp4")
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise SystemExit(f"El ejemplo ya existe: {output}. Usa --output con otra ruta si necesitas otro.")
    executable = Path(sys.executable).parent / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    filters = (
        "drawtext=text='A readable form':fontcolor=black:fontsize=40:x=50:y=45,"
        "drawtext=text='1. Align labels to the left':fontcolor=black:fontsize=30:x=50:y=120,"
        "drawtext=text='2. Use equal spacing between fields':fontcolor=black:fontsize=30:x=50:y=175,"
        "drawtext=text='Name':fontcolor=black:fontsize=25:x=50:y=270,"
        "drawtext=text='Email':fontcolor=black:fontsize=25:x=50:y=350,"
        "drawbox=x=180:y=260:w=650:h=50:color=gray:t=2,"
        "drawbox=x=180:y=340:w=650:h=50:color=gray:t=2,"
        "drawtext=text='Same left edge - Same vertical gap':fontcolor=black:fontsize=25:x=50:y=460"
    )
    run([str(executable), "-n", "-f", "lavfi", "-i", "color=c=white:s=960x540:d=8",
         "-vf", filters, "-an", "-pix_fmt", "yuv420p", str(output)])
    print(f"Ejemplo creado: {output}\nCópialo a tu carpeta de entrada y abre la Bóveda.")


if __name__ == "__main__":
    main()
