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
TRAIL = ((60, ".29"), (120, ".14"), (180, ".06"))
PAUSE = 100
CENTER_HOLD = 140
PIXELS_PER_MS = D(".16")
SEGMENT_DELAY = 100
BURST_DELAY = 90
BURST_LENGTH = 270
RESTORE = 360
RESTORE_SWEEP = 230
REAPPEAR = 360
PULSE_LENGTH = D(280)
CELL_SIZE = 12


def static_view(consumed, frames):
    colors = "".join(
        f".c.{name}{{{frames[name][min(frames[name])]}}}"
        for name in sorted(consumed)
    )
    return (
        "@media(prefers-reduced-motion:reduce){"
        "svg *{animation:none!important}"
        ".rf-snake,.rf-impact,.rf-sparks,.rf-pulses{display:none}"
        + colors + "}"
    )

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


def coords(transform):
    return tuple(D(value) for value in POSITION.fullmatch(transform).groups())


def translate(x, y):
    return f"transform:translate({x:.10f}px,{y:.10f}px)"


def return_path(head_frames, head, clip, end):
    x, y = coords(position(head_frames, end))
    left, top = (D(clip.get(axis)) for axis in ("x", "y"))
    center_x = left + D(clip.get("width")) / 2
    middle_y = top + D(clip.get("height")) / 2
    head_x, head_y = (D(head.get(axis)) for axis in ("x", "y"))
    half_width = D(head.get("width")) / 2
    half_height = D(head.get("height")) / 2

    center = center_x - head_x - half_width
    middle = middle_y - head_y - half_height
    wall = top - head_y
    time = end + PAUSE
    path = {time: translate(x, y)}
    for next_x, next_y in ((x, middle), (center, middle)):
        time += (abs(next_x - x) + abs(next_y - y)) / PIXELS_PER_MS
        path[time] = translate(next_x, next_y)
        x, y = next_x, next_y

    time += CENTER_HOLD
    path[time] = translate(center, middle)
    time += abs(middle - wall) / PIXELS_PER_MS
    path[time] = translate(center, wall)
    return path, time, center_x, top


def movement(frames, path, end, impact, reset, duration, lag=0, delay=0):
    result = {D(0): position(frames, 0)}
    join = min(end + lag + delay, impact)
    result.update({time + delay: value for time, value in frames.items() if time + delay < join})
    result[join] = position(frames, join - delay)

    for time, value in path.items():
        shifted = time + lag + delay
        if shifted <= impact:
            result[shifted] = value
    if impact > join:
        result[impact] = position(path, impact - lag - delay)

    # While invisible the segments snap back to their original coordinates.
    result[impact] += ";animation-timing-function:steps(1,end)"
    result[reset] = result[0]
    result[duration] = result[0]
    return result


def restore(frames, end, restore_at, restore_end, duration, initial):
    result = {time: value for time, value in frames.items() if time <= end}
    final = frames[max(result)]
    result[end] = final
    result[restore_at] = final + ";animation-timing-function:ease-in-out"
    result[restore_end] = initial
    result[duration] = initial
    return result


def clipped_group(root, cells, segments):
    # Keep the same grid clipping as the original profile workflow.
    left = min(D(cell.get("x")) for cell in cells) - 2
    top = min(D(cell.get("y")) for cell in cells) - 2
    right = max(D(cell.get("x")) for cell in cells) + CELL_SIZE + 2
    bottom = max(D(cell.get("y")) for cell in cells) + CELL_SIZE + 2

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


def reentry_clip(clip, tracks, frames, segments, impact, reset, duration):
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
        impact: regular + ";animation-timing-function:steps(1,end)",
        reset: reentry,
        duration: reentry,
    }, duration) + f"#rf-grid-clip rect{{animation:rf-reentry-clip {duration}ms linear infinite}}"


def collision_effect(root, x, top, impact, burst, duration):
    # The grid boundary stays fixed. Only the ring and six small sparks animate.
    ET.SubElement(root, SVG + "circle", {
        "class": "rf-impact", "cx": str(x), "cy": str(top), "r": "5",
    })
    css = render("rf-impact", {
        D(0): "opacity:0;transform:scale(.65)",
        impact: "opacity:0;transform:scale(.65)",
        impact + 40: "opacity:.45;transform:scale(1)",
        burst + 100: "opacity:0;transform:scale(1.7)",
        duration: "opacity:0;transform:scale(1.7)",
    }, duration)
    css += (
        ".rf-impact{fill:none;stroke:var(--cs);stroke-width:1.4px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-impact {duration}ms ease-out infinite}}"
    )

    sparks = ET.SubElement(root, SVG + "g", {"class": "rf-sparks", "fill": "var(--cs)"})
    for index, (dx, dy) in enumerate(((-16, 1), (-12, 10), (-5, 14), (5, 14), (12, 10), (16, 1))):
        name = f"rf-spark-{index}"
        ET.SubElement(sparks, SVG + "circle", {
            "class": name, "cx": str(x + D(dx) / 6),
            "cy": str(top + 2 + D(dy) / 6), "r": "1.3",
        })
        css += render(name, {
            D(0): "opacity:0;" + translate(0, 0),
            burst: "opacity:0;" + translate(0, 0),
            burst + 40: "opacity:.55;" + translate(D(dx) / 3, D(dy) / 3),
            burst + BURST_LENGTH: "opacity:0;" + translate(dx, dy),
            duration: "opacity:0;" + translate(dx, dy),
        }, duration)
        css += f".{name}{{animation:{name} {duration}ms ease-out infinite}}"
    return css


def contribution_pulses(root, cells, frames, end, duration):
    pulses = ET.Element(SVG + "g", {"class": "rf-pulses", "aria-hidden": "true"})
    snake_layer = root.find(f"{SVG}g[@clip-path]")
    root.insert(list(root).index(snake_layer), pulses)
    css = [
        ".rf-pulse{opacity:0;fill:none;stroke:var(--cs);stroke-width:1.1px;"
        "transform-box:fill-box;transform-origin:center}",
    ]
    for cell in cells:
        classes = cell.get("class").split()
        if len(classes) == 1:
            continue
        track = frames[classes[1]]
        first_color = track[min(track)]
        eaten = next((time for time, value in track.items() if value != first_color), None)
        if eaten is None or eaten > end:
            continue
        name = f"rf-pulse-{len(pulses)}"
        ET.SubElement(pulses, SVG + "circle", {
            "class": f"rf-pulse {name}",
            "cx": str(D(cell.get("x")) + CELL_SIZE / D(2)),
            "cy": str(D(cell.get("y")) + CELL_SIZE / D(2)),
            "r": "3",
        })
        hidden_start = "opacity:0;transform:scale(.65)"
        hidden_end = "opacity:0;transform:scale(1.9)"
        css.append(render(name, {
            D(0): hidden_start,
            eaten: hidden_start,
            eaten + 45: "opacity:.65;transform:scale(1.1);animation-timing-function:ease-out",
            eaten + PULSE_LENGTH: hidden_end,
            duration: hidden_end,
        }, duration))
        css.append(f".{name}{{animation:{name} {duration}ms linear infinite}}")
    return "".join(css)


def add_face(snake, head, track, movement_frames, impact, reset, duration):
    x = D(head.get("x")) + D(head.get("width")) / 2
    y = D(head.get("y")) + D(head.get("height")) / 2
    face = ET.SubElement(snake, SVG + "g", {"class": "rf-face", "aria-hidden": "true"})
    gaze = ET.SubElement(face, SVG + "g", {"class": "rf-gaze"})
    for offset in (-3, 3):
        ET.SubElement(gaze, SVG + "circle", {
            "cx": str(x + 2), "cy": str(y + offset), "r": "1.85", "fill": "#fff",
        })
        ET.SubElement(gaze, SVG + "circle", {
            "cx": str(x + D("2.55")), "cy": str(y + offset), "r": ".95", "fill": "#10243d",
        })

    stops = sorted(time for time in movement_frames if time <= impact)
    angles = {}
    for start, finish in zip(stops, stops[1:]):
        start_x, start_y = coords(movement_frames[start])
        end_x, end_y = coords(movement_frames[finish].split(";", 1)[0])
        dx, dy = end_x - start_x, end_y - start_y
        if dx or dy:
            if abs(dx) >= abs(dy):
                angle = 0 if dx > 0 else 180
            else:
                angle = 90 if dy > 0 else 270
            if not angles or angle != next(reversed(angles.values())):
                angles[start] = angle

    first = next(iter(angles.values()), 0)
    angles[D(0)] = first
    angles[reset] = angles[duration] = first
    css = render("rf-gaze", {time: f"transform:rotate({angle}deg)" for time, angle in angles.items()}, duration)
    css += f".rf-gaze{{transform-origin:{x}px {y}px;animation:rf-gaze {duration}ms steps(1,end) infinite}}"
    return css + f".rf-face{{animation:{track} {duration}ms linear infinite}}"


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
        style.text = source + static_view(consumed, frames)
        return

    if not consumed.issubset(frames) or not set(tracks).issubset(frames):
        raise ValueError("Missing keyframes for contribution cells or snake")
    if any(not POSITION.fullmatch(value) for name in tracks for value in frames[name].values()):
        raise ValueError("Unexpected snake position format")

    # The final 100% cell mark only holds the empty color. The preceding mark
    # is the moment the contribution actually finishes disappearing.
    end = max(max(time for time in frames[name] if time < original) for name in consumed)
    _, snake = clipped_group(root, cells, segments)
    clip = root.find(f"{SVG}defs/{SVG}clipPath/{SVG}rect")
    path, impact, center_x, wall = return_path(frames[tracks[0]], segments[0], clip, end)
    burst = impact + BURST_DELAY
    restore_at = burst + 110
    reset = restore_at + RESTORE + RESTORE_SWEEP
    duration = reset + REAPPEAR
    lags = {name: index * SEGMENT_DELAY for index, name in enumerate(tracks)}
    positions = {}
    grid_width = D(clip.get("width"))
    grid_left = D(clip.get("x"))
    for cell in cells:
        classes = cell.get("class").split()
        if len(classes) > 1:
            positions.setdefault(classes[1], D(cell.get("x")))

    updated = {}
    for name, track in frames.items():
        if name in lags:
            updated[name] = movement(track, path, end, impact, reset, duration, lags[name])
        elif name in consumed:
            delay = (positions[name] - grid_left) / grid_width * RESTORE_SWEEP
            start = restore_at + delay
            updated[name] = restore(track, end, start, start + RESTORE, duration, track[min(track)])
        elif name.startswith("u"):
            updated[name] = restore(track, end, restore_at, reset, duration, "transform:scale(0,1)")
        else:
            raise ValueError(f"Unrecognized animation track: {name}")

    css = KEYFRAMES.sub(lambda match: render(match[1], updated[match[1]], duration), source)
    css = DURATION.sub(lambda match: f"{match[1]}{duration}ms", css)
    css += reentry_clip(clip, tracks, frames, segments, impact, reset, duration)

    tail = segments[-1]
    for index, (delay, opacity) in enumerate(TRAIL):
        name = f"rf-trail-{index}"
        echo = deepcopy(tail)
        echo.set("class", name)
        snake.insert(0, echo)
        trace = movement(frames[tracks[-1]], path, end, impact, reset, duration, lags[tracks[-1]], delay)
        css += render(name, trace, duration)
        css += f".{name}{{fill:var(--cs);opacity:{opacity};filter:blur(.65px);animation:{name} {duration}ms linear infinite}}"

    css += render("rf-fade", {
        D(0): "opacity:1",
        burst: "opacity:1;animation-timing-function:ease-out",
        burst + 170: "opacity:0",
        reset: "opacity:0;animation-timing-function:ease-in-out",
        duration: "opacity:1",
    }, duration)
    css += f".rf-snake{{animation:rf-fade {duration}ms linear infinite}}"
    segments[0].set("class", f"{segments[0].get('class')} rf-head")
    css += ".rf-head{stroke:var(--cs);stroke-width:.9px;paint-order:stroke fill}"
    css += add_face(snake, segments[0], tracks[0], updated[tracks[0]], impact, reset, duration)
    css += contribution_pulses(root, cells, frames, end, duration)
    css += collision_effect(root, center_x, wall, impact, burst, duration)
    style.text = css + static_view(consumed, frames)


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
