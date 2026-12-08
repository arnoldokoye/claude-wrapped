#!/usr/bin/env python3
"""Render the story to a smooth MP4, one frame at a time (1080x1920, 30 fps).

The page's #frames mode pauses its clock; each step advances it by one frame, then we screenshot.
usage: <python with playwright> record.py page.html out.mp4 [ffmpeg]
"""
import pathlib, subprocess, sys
from playwright.sync_api import sync_playwright

FPS = 30

def main(html, out, ffmpeg="ffmpeg"):
    enc = subprocess.Popen([ffmpeg, "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-i", "-",
                            "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
                            "-movflags", "+faststart", out], stdin=subprocess.PIPE)
    n = 0
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
        pg.goto(pathlib.Path(html).resolve().as_uri() + "#frames")
        pg.wait_for_function("window.__ready === true", timeout=60000)
        tail = None
        while True:
            done = pg.evaluate(f"window.__step({1000 / FPS})")
            enc.stdin.write(pg.screenshot(type="jpeg", quality=94))
            n += 1
            if done and tail is None:
                tail = FPS // 2
            if tail is not None:
                tail -= 1
                if tail <= 0:
                    break
            if n > FPS * 240:
                break
        b.close()
    enc.stdin.close(); enc.wait()
    print(f"{n} frames, {n / FPS:.1f}s -> {out}")

if __name__ == "__main__":
    main(*sys.argv[1:])
