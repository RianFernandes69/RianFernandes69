"""Add effects to the CSS timeline emitted by Platane/snk/svg-only@v3."""
import argparse
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import re
import xml.etree.ElementTree as ET

SVG = "{http://www.w3.org/2000/svg}"
ET.register_namespace("", SVG[1:-1])
KEYFRAMES = re.compile(r"@keyframes ([a-z][a-z0-9]*)\{((?:[^{}]+\{[^{}]+\})+)\}")
FRAME = re.compile(r"([\d.,%]+)\{([^{}]+)\}")
POSITION = re.compile(r"transform:translate\((-?[\d.]+)px,(-?[\d.]+)px\)")
DURATION = re.compile(r"(\.([cus])\{[^{}]*?animation:[^{}]*?)(\d+)ms")
TRAIL = ((85, ".24"), (170, ".10"))
PAUSE = 250
DISSOLVE = 1350
RESTORE = 600
REAPPEAR = 400
FADE_END = PAUSE + DISSOLVE
RESET_AT = FADE_END + RESTORE
ENDING = RESET_AT + REAPPEAR


def unpack(body, duration):
    frames = {}
    for offsets, value in FRAME.findall(body):
        for offset in offsets.split(","):
            frames[D(offset.removesuffix("%")) * duration / 100] = value
    if not frames or "".join(f"{o}{{{v}}}" for o, v in FRAME.findall(body)) != body:
        raise ValueError("Unexpected contribution animation format")
    return dict(sorted(frames.items()))


def render(name, frames, duration):
    body = "".join(
        f"{time / duration * 100:.10f}%{{{value}}}"
        for time, value in sorted(frames.items())
    )
    return f"@keyframes {name}{{{body}}}"


def position(frames, time):
    if time <= min(frames):
        return frames[min(frames)]
    if time >= max(frames):
        return frames[max(frames)]
    if time in frames:
        return frames[time]

    before = max(mark for mark in frames if mark < time)
    after = min(mark for mark in frames if mark > time)
    progress = (time - before) / (after - before)
    first, last = (POSITION.fullmatch(frames[mark]).groups() for mark in (before, after))
    x, y = (D(a) + (D(b) - D(a)) * progress for a, b in zip(first, last))
    return f"transform:translate({x:.10f}px,{y:.10f}px)"


def movement(frames, end, duration, delay=0):
    result = {D(0): position(frames, 0)}
    result.update({time + delay: value for time, value in frames.items() if time + delay < end})
    result[end] = position(frames, end - delay)
    result[end + FADE_END] = result[end] + ";animation-timing-function:steps(1,end)"
    result[end + RESET_AT] = result[0]
    result[duration] = result[0]
    return result


def restore(frames, end, duration, initial):
    result = {time: value for time, value in frames.items() if time <= end}
    final = frames[max(result)]
    result[end] = final
    result[end + FADE_END] = final + ";animation-timing-function:ease-in-out"
    result[end + RESET_AT] = initial
    result[duration] = initial
    return result


def dissolve(start, end, reset, duration):
    return {
        D(0): "opacity:1",
        start: "opacity:1;animation-timing-function:ease-in-out",
        end: "opacity:0;animation-timing-function:steps(1,end)",
        reset: "opacity:1",
        duration: "opacity:1",
    }


def clipped_group(root, cells, segments):
    # Keep the same grid clipping as the original profile workflow.
    left = min(D(cell.get("x")) for cell in cells) - 2
    top = min(D(cell.get("y")) for cell in cells) - 2
    right = max(D(cell.get("x")) for cell in cells) + 14
    bottom = max(D(cell.get("y")) for cell in cells) + 14

    defs = ET.Element(SVG + "defs")
    clip = ET.SubElement(defs, SVG + "clipPath", id="rf-grid-clip", clipPathUnits="userSpaceOnUse")
    ET.SubElement(clip, SVG + "rect", x=str(left), y=str(top), width=str(right-left), height=str(bottom-top))
    root.insert(0, defs)

    group = ET.SubElement(root, SVG + "g", {"clip-path": "url(#rf-grid-clip)"})
    snake = ET.SubElement(group, SVG + "g", {"class": "rf-snake"})
    for segment in segments:
        root.remove(segment)
        snake.append(segment)
    return group, snake


def reentry_clip(root, tracks, frames, segments, end, duration):
    clip = root.find(f"{SVG}defs/{SVG}clipPath/{SVG}rect")
    top = D(clip.get("y"))
    bottom = top + D(clip.get("height"))
    start_top = min(
        D(POSITION.fullmatch(position(frames[name], 0))[2]) + D(segment.get("y"))
        for name, segment in zip(tracks, segments)
    ) - 1
    if start_top >= top:
        return ""

    # The original starting pose sits above the grid. Reveal it during the
    # fade-in and restore the grid clip as the unchanged opening path enters it.
    regular = f"y:{top}px;height:{bottom - top}px"
    reentry = f"y:{start_top}px;height:{bottom - start_top}px"
    return render("rf-reentry-clip", {
        D(0): reentry + ";animation-timing-function:ease-in-out",
        D(200): regular,
        end + FADE_END: regular + ";animation-timing-function:steps(1,end)",
        end + RESET_AT: reentry,
        duration: reentry,
    }, duration) + f"#rf-grid-clip rect{{animation:rf-reentry-clip {duration}ms linear infinite}}"


def add_effects(root, cells, segments, style):
    source = style.text or ""
    durations = {name: D(ms) for _, name, ms in DURATION.findall(source)}
    if set(durations) != {"c", "u", "s"} or len(set(durations.values())) != 1:
        raise ValueError("Unexpected contribution animation durations")

    original = durations["s"]
    frames = {name: unpack(body, original) for name, body in KEYFRAMES.findall(source)}
    consumed = {cell.get("class").split()[1] for cell in cells if len(cell.get("class").split()) > 1}
    tracks = [segment.get("class").split()[1] for segment in segments]
    if not consumed:
        clipped_group(root, cells, segments)
        return

    if not consumed.issubset(frames) or not set(tracks).issubset(frames):
        raise ValueError("Missing keyframes for contribution cells or snake")
    if any(not POSITION.fullmatch(value) for name in tracks for value in frames[name].values()):
        raise ValueError("Unexpected snake position format")

    # The final 100% cell mark only holds the empty color. The preceding mark
    # is the moment the contribution actually finishes disappearing.
    end = max(max(time for time in frames[name] if time < original) for name in consumed)
    duration = end + ENDING
    updated = {}
    for name, track in frames.items():
        if name in tracks:
            updated[name] = movement(track, end, duration)
        elif name in consumed:
            updated[name] = restore(track, end, duration, track[min(track)])
        elif name.startswith("u"):
            updated[name] = restore(track, end, duration, "transform:scale(0,1)")
        else:
            raise ValueError(f"Unrecognized animation track: {name}")

    css = KEYFRAMES.sub(lambda match: render(match[1], updated[match[1]], duration), source)
    css = DURATION.sub(lambda match: f"{match[1]}{duration}ms", css)
    group, snake = clipped_group(root, cells, segments)
    css += reentry_clip(root, tracks, frames, segments, end, duration)

    # Fade the segments independently while their original transforms are held.
    stagger = D(570) / max(1, len(segments) - 1)
    fade_length = DISSOLVE - stagger * (len(segments) - 1)
    for index, segment in enumerate(reversed(segments)):
        name = f"rf-dissolve-{index}"
        wrapper = ET.Element(SVG + "g", {"class": name})
        snake.insert(list(snake).index(segment), wrapper)
        snake.remove(segment)
        wrapper.append(segment)
        start = end + PAUSE + stagger * index
        css += render(name, dissolve(start, start + fade_length, end + RESET_AT, duration), duration)
        css += f".{name}{{animation:{name} {duration}ms linear infinite}}"

    # Echo the tail at two earlier times and taper both echoes with the tail.
    tail = segments[-1]
    trail = ET.Element(SVG + "g", {"class": "rf-trail-fade"})
    snake.insert(0, trail)
    css += render("rf-trail-fade", dissolve(
        end + PAUSE, end + PAUSE + fade_length, end + RESET_AT, duration,
    ), duration)
    css += f".rf-trail-fade{{animation:rf-trail-fade {duration}ms linear infinite}}"
    for index, (delay, opacity) in enumerate(TRAIL):
        name = f"rf-trail-{index}"
        echo = deepcopy(tail)
        echo.set("class", name)
        trail.insert(0, echo)
        css += render(name, movement(frames[tracks[-1]], end, duration, delay), duration)
        css += f".{name}{{fill:var(--cs);opacity:{opacity};filter:blur(.65px);animation:{name} {duration}ms linear infinite}}"

    head = segments[0]
    x, y = (D(value) for value in POSITION.fullmatch(position(frames[tracks[0]], end)).groups())
    center_x = x + D(head.get("x")) + D(head.get("width")) / 2
    center_y = y + D(head.get("y")) + D(head.get("height")) / 2
    ET.SubElement(group, SVG + "circle", {
        "class": "rf-pulse", "cx": str(center_x), "cy": str(center_y), "r": "6",
    })

    css += render("rf-fade", {
        D(0): "opacity:1;animation-timing-function:steps(1,end)",
        end + FADE_END: "opacity:0",
        end + RESET_AT: "opacity:0;animation-timing-function:ease-in-out",
        duration: "opacity:1",
    }, duration)
    css += render("rf-pulse", {
        D(0): "opacity:0;transform:scale(.75)",
        end: "opacity:0;transform:scale(.75)",
        end + 75: "opacity:.24;transform:scale(1)",
        end + 290: "opacity:0;transform:scale(1.55)",
        duration: "opacity:0;transform:scale(1.55)",
    }, duration)
    css += f".rf-snake{{animation:rf-fade {duration}ms linear infinite}}"
    css += (
        ".rf-pulse{fill:none;stroke:var(--cs);stroke-width:1.4px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-pulse {duration}ms linear infinite}}"
    )
    style.text = css


def refine(source, destination):
    tree = ET.parse(source)
    root = tree.getroot()
    style = root.find(SVG + "style")
    cells = [rect for rect in root.findall(SVG + "rect") if "c" in rect.get("class", "").split()]
    segments = [rect for rect in root.findall(SVG + "rect") if "s" in rect.get("class", "").split()]
    if style is None or not cells or not segments:
        raise ValueError(f"Missing contribution grid, style or snake in {source}")
    add_effects(root, cells, segments, style)
    tree.write(destination, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    for path in parser.parse_args().files:
        refine(path, path)
