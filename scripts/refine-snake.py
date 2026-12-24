"""Add effects to the CSS timeline emitted by Platane/snk/svg-only@v3."""
import argparse
from bisect import bisect_left, bisect_right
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
# Overlapping strokes taper from the tail to the faint tip of the wake.
TRAIL = (
    (42, "1", ".018"), (39, "1.6", ".036"), (36, "2.3", ".055"),
    (33, "3", ".08"), (30, "3.7", ".10"), (27, "4.4", ".12"),
    (24, "5", ".14"), (20, "5.8", ".17"), (16, "6.6", ".20"),
    (12, "7.4", ".23"), (8, "8.2", ".26"), (4, "9", ".29"),
)
PIXELS_PER_MS = D(".16")
BURST_DELAY = 90
BURST_LENGTH = 270
RESTORE = 360
MIN_WAVE_TIME = 780
REAPPEAR = 470
PULSE_LENGTH = D(280)
CELL_SIZE = 12
CELL_STEP = CELL_SIZE + 4
COMBO_GAP = 275
RESPAWN_STEP = 85


def static_view(consumed, frames):
    colors = "".join(
        f".c.{name}{{{frames[name][min(frames[name])]}}}"
        for name in sorted(consumed)
    )
    return (
        "@media(prefers-reduced-motion:reduce){"
        "svg *{animation:none!important}"
        ".rf-restart,.rf-snake,.rf-impact,.rf-sparks,.rf-pulses,.rf-effects,.rf-wall-flash{display:none}"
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


def round_corners(frames):
    """Retain the original timing and soften only perpendicular turns."""
    result = dict(frames)
    times = list(frames)
    points = [coords(frames[time]) for time in times]
    for i in range(1, len(times) - 1):
        left, turn, right = times[i - 1:i + 2]
        before, corner, after = points[i - 1:i + 2]
        enter = tuple(b - a for a, b in zip(before, corner))
        leave = tuple(b - a for a, b in zip(corner, after))
        if not any(enter) or not any(leave) or sum(a * b for a, b in zip(enter, leave)):
            continue
        # Limit both the time and the distance trimmed from long straight runs.
        lead = min((turn - left) * D(".44"), D(80), (turn - left) * 8 / max(map(abs, enter)))
        follow = min((right - turn) * D(".44"), D(80), (right - turn) * 8 / max(map(abs, leave)))
        start = tuple(p - v * lead / (turn - left) for p, v in zip(corner, enter))
        finish = tuple(p + v * follow / (right - turn) for p, v in zip(corner, leave))
        first_control = tuple(a + D(".78") * (b - a) for a, b in zip(start, corner))
        last_control = tuple(a + D(".78") * (b - a) for a, b in zip(finish, corner))
        del result[turn]
        for step in range(9):
            blend = D(step) / 8
            prev = 1 - blend
            point = tuple(prev ** 3 * a + 3 * prev ** 2 * blend * b + 3 * prev * blend ** 2 * c + blend ** 3 * d
                          for a, b, c, d in zip(start, first_control, last_control, finish))
            result[turn - lead + (lead + follow) * blend] = translate(*point)
    return dict(sorted(result.items()))


def slow_collection(frames, head, first, last, original):
    """Stretch the eating phase, retaining the opening and easing both speed changes."""
    span = last - first
    if span <= 0:
        return frames, last, original
    ramp = min(D(220), span / 3)
    stretch = D(".54")
    added = stretch * (span - ramp)
    track = frames[head]
    for time in (first, first + ramp / 2, first + ramp, last - ramp, last - ramp / 2, last):
        track[time] = position(track, time)

    def retime(time):
        elapsed = time - first
        if elapsed <= 0:
            return time
        if elapsed < ramp:
            return time + stretch * elapsed * elapsed / (2 * ramp)
        if elapsed <= span - ramp:
            return time + stretch * (elapsed - ramp / 2)
        if elapsed < span:
            return time + added - stretch * (span - elapsed) ** 2 / (2 * ramp)
        return time + added

    updated = {name: {retime(t): value for t, value in sorted(track.items())}
               for name, track in frames.items()}
    return updated, retime(last), retime(original)


def inside_calendar(track, clip, end):
    """Join wall crossings without reflecting the head back into its body."""
    bounds = [
        (D(clip.get(axis)), D(clip.get(axis)) + D(clip.get(size)) - CELL_STEP)
        for axis, size in (("x", "width"), ("y", "height"))
    ]
    limited = {}
    entered = False
    previous = None
    for time, value in sorted(track.items()):
        point = coords(value)
        inside = all(lo <= p <= hi for p, (lo, hi) in zip(point, bounds))
        if time > end or (not entered and not inside):
            limited[time] = value
            continue
        entered = True
        if previous is not None:
            before, start = previous
            for a, b, (lo, hi) in zip(start, point, bounds):
                for wall in (lo, hi):
                    if min(a, b) < wall < max(a, b):
                        fraction = (wall - a) / (b - a)
                        crossing = tuple(x + (y - x) * fraction for x, y in zip(start, point))
                        if all(l <= v <= h for v, (l, h) in zip(crossing, bounds)):
                            limited[before + (time - before) * fraction] = translate(*crossing)
        # Leave the full detour time for the glide between entry and exit.
        # The body and trail then traverse this same curve by arc length.
        if inside:
            limited[time] = value
        previous = time, point
    limited[end] = track[end]
    return dict(sorted(limited.items()))


def trace_pickups(track, cells, frames, clip, head, end, size):
    """Keep pickup times fixed and route around the last occupied squares."""
    center = rect_center(head)
    targets = {}
    for cell in cells:
        names = cell.get("class").split()
        if len(names) > 1:
            eaten = next(t for t, v in frames[names[1]].items() if v == "fill:var(--ce)")
            targets[eaten] = tuple(a - b for a, b in zip(contribution_center(cell), center))
    times = sorted(targets)
    if len(times) < 2:
        return track
    width, height = (D(clip.get(k)) for k in ("width", "height"))
    result = {t: v for t, v in track.items() if t < times[0] or t > end}
    result[times[0]] = translate(*targets[times[0]])
    history = (targets[times[0]],)
    remaining = set(targets.values())
    step = CELL_STEP
    for start, finish in zip(times, times[1:]):
        goal = targets[finish]
        remaining.discard(history[-1])
        # Search short grid paths, preferring the original route and gentle turns.
        paths = {history: (0, ())}
        best = None
        minimum = int(sum(map(abs, (a-b for a,b in zip(history[-1], goal)))) // step)
        for count in range(1, minimum + 5):
            candidates = {}
            for body, (cost, path) in paths.items():
                x, y = body[-1]
                for point in ((x+step,y),(x-step,y),(x,y+step),(x,y-step)):
                    a, b = point
                    if not (0 <= a < width and 0 <= b < height) or point in body:
                        continue
                    if point in remaining and point != goal:
                        continue
                    if abs(a-goal[0])+abs(b-goal[1]) > (minimum+4-count)*step:
                        continue
                    turn = len(body)>1 and a != body[-2][0] and b != body[-2][1]
                    score = cost + 1 + .35 * turn
                    route = path + (point,)
                    if point == goal:
                        if best is None or score < best[0]:
                            best = score, route
                        continue
                    key = (*body, point)[-size:]
                    if key not in candidates or score < candidates[key][0]:
                        candidates[key] = score, route
            if best or not candidates:
                break
            paths = candidates
        if not best:
            return track
        route = best[1]
        history = (history + route)[-size:]
        for index, point in enumerate(route, 1):
            result[start + (finish-start)*index/len(route)] = translate(*point)
    return dict(sorted(result.items()))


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
    # Round both bends while keeping the original budget for the return.
    time = end + (abs(middle-y) + abs(center-x) + abs(wall-middle)) / PIXELS_PER_MS + 219
    path = {}
    for step in range(1, 97):
        t = D(step) / 96
        u = 1 - t
        # Horizontal tangents through the middle, vertical at the wall.
        px = x + (center - x) * t * t * (3 - 2 * t)
        py = u**3 * y + 3*u*t*middle + t**3 * wall
        path[end + (time - end) * t] = translate(px, py)
    return path, time, center_x, top


def movement(frames, path, end, impact, reset, duration):
    result = {D(0): position(frames, 0)}
    result.update({time: value for time, value in frames.items() if time < end})
    result[end] = position(frames, end)

    for time, value in path.items():
        if time >= end:
            result[time] = value

    # Ease into the first step without moving the timestamp of the first cell.
    for (start, initial), (finish, final) in zip(sorted(result.items()), sorted(result.items())[1:]):
        if coords(initial) == coords(final):
            continue
        for step in range(1, 8):
            fraction = D(step) / 8
            eased = fraction * fraction * (3 - 2 * fraction)
            point = tuple(a + (b - a) * eased for a, b in zip(coords(initial), coords(final)))
            result[start + (finish - start) * fraction] = translate(*point)
        break

    return close_track(result, impact, reset, duration)


def close_track(result, impact, reset, duration):
    # While invisible the segments snap back to their original coordinates.
    result[impact] += ";animation-timing-function:steps(1,end)"
    result[reset] = result[duration] = result[D(0)]
    return result


def rect_center(rect):
    return tuple(D(rect.get(axis)) + D(rect.get(size)) / 2
                 for axis, size in (("x", "width"), ("y", "height")))


def shared_route(head_track, frames, tracks, segments, impact):
    """Measure the curve from the opening tail pose through the head's final position."""
    centers = [rect_center(segment) for segment in segments]
    starting = [
        tuple(a + b for a, b in zip(center, coords(position(frames[name], 0))))
        for center, name in zip(centers, tracks)
    ]
    route = [(D(0), starting[-1])]

    def append(point):
        length, previous = route[-1]
        distance = sum((a - b) ** 2 for a, b in zip(point, previous)).sqrt()
        if distance:
            route.append((length + distance, point))
        return route[-1][0]

    starts = [route[0][0]]
    for point in reversed(starting[:-1]):
        starts.append(append(point))
    lead = starts[-1]
    timeline = []
    for time, value in sorted(head_track.items()):
        if time > impact:
            break
        point = tuple(a + b for a, b in zip(centers[0], coords(value.split(";", 1)[0])))
        timeline.append((time, append(point)))
    return route, timeline, [lead - start for start in reversed(starts)]


def follow_route(route, timeline, distance, rect, impact, reset, duration):
    """Insert a keyframe each time the follower crosses a vertex of the shared curve."""
    lengths = [length for length, _ in route]
    center = rect_center(rect)
    events = dict(timeline)
    for (start, before), (finish, after) in zip(timeline, timeline[1:]):
        if before == after:
            continue
        left = bisect_right(lengths, before - distance)
        right = bisect_left(lengths, after - distance)
        for corner in lengths[left:right]:
            fraction = (corner + distance - before) / (after - before)
            events[start + (finish - start) * fraction] = corner + distance

    result = {}
    for time, advance in events.items():
        target = max(lengths[0], advance - distance)
        index = bisect_right(lengths, target) - 1
        length, point = route[index]
        if index + 1 < len(route):
            next_length, next_point = route[index + 1]
            fraction = (target - length) / (next_length - length)
            point = tuple(a + (b - a) * fraction for a, b in zip(point, next_point))
        result[time] = translate(*(a - b for a, b in zip(point, center)))
    return close_track(result, impact, reset, duration)


def restore(frames, end, restore_at, restore_end, duration, initial):
    result = {time: value for time, value in frames.items() if time <= end}
    final = frames[max(result)]
    if final == "fill:var(--ce)":
        # Fade only the collected square, once, under the passing body.
        pickup = min(t for t, value in result.items() if value == final)
        result = {t: v for t, v in result.items() if t < pickup - 95}
        result[max(D(0), pickup - 95)] = initial + ";animation-timing-function:ease-in-out"
        result[pickup] = final
    result[D(0)] = initial
    result[end] = final
    result[restore_at] = final + ";animation-timing-function:ease-in-out"
    result[restore_end] = initial
    result[duration] = initial
    return result


def clipped_group(root, cells, segments):
    # The grid remains fixed. The head route is corrected before generating the body.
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


def combo_glow(beats, restore_at, wave_time, formation, duration):
    """Pass the wave's remaining light across the loop and into the opening body."""
    residual = wave_light(D(1)) if beats else D(0)
    seam = f"opacity:{residual:.5f}"
    frames = {D(0): seam, duration: seam}
    if beats:
        # Keep the gain while the halo crosses the wall and approaches the tail.
        frames[formation[-1][0] + 210] = "opacity:0"
        level = D(0)
        for index, beat in enumerate(beats, 1):
            following = beats[index] if index < len(beats) else restore_at
            rise = min(D(175), (following - beat) * D(".8"))
            frames[beat] = f"opacity:{level:.5f};animation-timing-function:ease-in-out"
            level = D(index) / len(beats)
            frames[beat + rise] = f"opacity:{level:.5f}"
        frames[restore_at] = "opacity:1;animation-timing-function:ease-in-out"
        for step in range(1, 13):
            progress = D(step) / 12
            frames[restore_at + wave_time * progress] = f"opacity:{wave_light(progress):.5f}"
    return render("rf-wake-charge", frames, duration) + (
        f".rf-wake-charge{{animation:rf-wake-charge {duration}ms linear infinite}}"
    )


def continuous_trail(layer, route, timeline, gap, wall_point, path, first_cell, end, impact, duration):
    """One closed stroke follows the tail, the wall pulse and the return to spawn."""
    points = [point for _, point in route]
    lengths = [length for length, _ in route]
    advances = {time: max(D(0), length - gap) for time, length in timeline}
    # The tail stops short of the wall. Continue from its exact arc length
    # through the body, without tracing the last few cells twice.
    stop = bisect_left(lengths, advances[impact])
    points = points[:stop]
    lengths = lengths[:stop]
    length = lengths[-1]
    for time, value in sorted(path.items()):
        if time < impact:
            continue
        point = tuple(base + offset for base, offset in zip(wall_point, coords(value.split(";", 1)[0])))
        length += distance(points[-1], point)
        points.append(point)
        lengths.append(length)
        advances[time] = length

    # Reverse the closed curve so each dash extends behind its animated tip.
    # One period is exactly one lap, including at the 100% -> 0% boundary.
    curve = "M" + " L".join(f"{x:.5f},{y:.5f}" for x, y in reversed(points)) + " Z"
    glow = ET.SubElement(layer, SVG + "g", {"class": "rf-wake-charge"})
    # Both the soft edge and the bright core share the wake's exact dash position.
    for target, strokes in ((layer, TRAIL), (glow, ((35, "11", ".08"), (28, "14", ".10"),
                                                  (21, "16", ".12"), (19, "3", ".34")))):
        for span, width, opacity in strokes:
            ET.SubElement(target, SVG + "path", {
                "d": curve, "pathLength": f"{length:.5f}", "stroke-width": width,
                "opacity": opacity, "stroke-dasharray": f"{span} {length - span:.5f}",
            })
    offsets = {time: f"stroke-dashoffset:{advance:.5f}px" for time, advance in advances.items()}
    css = trail_feed(first_cell, end, impact, duration, points, lengths, advances)
    return css + render("rf-wake-motion", offsets, duration) + (
        ".rf-wake-charge path:last-child{stroke:#fff}"
        ".rf-wake path{fill:none;stroke:var(--cs);stroke-linecap:round;stroke-linejoin:round;"
        f"animation:rf-wake-motion {duration}ms linear infinite,rf-trail-feed {duration}ms linear infinite}}"
    )


def reentry_clip(clip, tracks, frames, segments, close_at, impact, reset, duration):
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
        close_at: regular,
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
        impact + 34: "opacity:.34;transform:scale(1)",
        burst + 48: "opacity:0;transform:scale(1.7)",
        duration: "opacity:0;transform:scale(1.7)",
    }, duration)
    css += (
        ".rf-impact{fill:none;stroke:var(--cs);stroke-width:1.4px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-impact {duration}ms ease-out infinite}}"
    )
    ET.SubElement(root, SVG + "circle", {
        "class": "rf-impact rf-ripple", "cx": str(x), "cy": str(top), "r": "8",
    })
    css += ".rf-ripple{stroke-width:.8px;stroke-opacity:.64;animation-delay:38ms}"
    wall = ET.SubElement(root, SVG + "g", {"class": "rf-wall-flash", "aria-hidden": "true"})
    for offset, width in ((D(0), "2.3"), (D(2), ".8")):
        ET.SubElement(wall, SVG + "line", {
            "x1": str(x - 14), "x2": str(x + 14), "y1": str(top + offset),
            "y2": str(top + offset), "stroke-width": width,
        })
    css += render("rf-wall-flash", {
        D(0): "opacity:0;transform:scaleX(.3)",
        impact: "opacity:0;transform:scaleX(.3)",
        impact + 42: "opacity:.78;transform:scaleX(1);animation-timing-function:ease-out",
        burst + 170: "opacity:0;transform:scaleX(2.5)",
        duration: "opacity:0;transform:scaleX(2.5)",
    }, duration)
    css += (
        ".rf-wall-flash{stroke:var(--cs);stroke-linecap:round;transform-box:fill-box;"
        f"transform-origin:center;animation:rf-wall-flash {duration}ms linear infinite}}"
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
            burst + 44: "opacity:.40;" + translate(D(dx) / 3, D(dy) / 3),
            burst + BURST_LENGTH: "opacity:0;" + translate(dx, dy),
            duration: "opacity:0;" + translate(dx, dy),
        }, duration)
        css += f".{name}{{animation:{name} {duration}ms ease-out infinite}}"
    return css


def wave_light(progress):
    remaining = 1 - max(D(0), min(D(1), progress))
    return D(".18") + D(".82") * remaining * remaining


def contribution_center(cell):
    # Platane assigns the dimensions of contribution squares via CSS.
    return tuple(D(cell.get(axis)) + D(CELL_SIZE) / 2 for axis in ("x", "y"))


def restore_sequence(cells, origin, radius, restore_at, wave_time):
    """Restore neighboring distances in a stable order, even on the same radius."""
    distances = {}
    for cell in cells:
        classes = cell.get("class").split()
        if len(classes) > 1:
            distances.setdefault(classes[1], distance(origin, contribution_center(cell)))
    ordered = sorted(distances, key=lambda name: (distances[name], name))
    starts = {}
    front = {D(0): D(0), D(1): radius}
    for index, name in enumerate(ordered):
        progress = D(".74") * distances[name] / radius + D(".26") * index / len(ordered)
        starts[name] = restore_at + wave_time * progress
        front[progress] = distances[name]
    return starts, front


def contribution_pulses(root, cells, frames, restore_starts, head, head_track,
                        first_cell, end, origin, restore_at, wave_time, duration):
    pulses = ET.Element(SVG + "g", {"class": "rf-pulses", "aria-hidden": "true"})
    snake_layer = root.find(f"{SVG}g[@clip-path]")
    root.insert(list(root).index(snake_layer), pulses)
    css = [
        ".rf-pulse{opacity:0;fill:none;stroke:var(--cs);stroke-width:1.1px;"
        "transform-box:fill-box;transform-origin:center}",

    ]
    collections = []
    for cell in cells:
        classes = cell.get("class").split()
        if len(classes) == 1:
            continue
        track = frames[classes[1]]
        first_color = track[min(track)]
        eaten = next((time for time, value in track.items() if value != first_color), None)
        if eaten is None or eaten > end:
            continue
        center = tuple(D(cell.get(axis)) + D(CELL_SIZE) / 2 for axis in ("x", "y"))
        collections.append((eaten, center))
        name = f"rf-pulse-{len(pulses)}"
        geometry = {
            "cx": str(center[0]), "cy": str(center[1]),
            "r": "3",
        }
        ET.SubElement(pulses, SVG + "circle", {"class": f"rf-pulse {name}", **geometry})
        hidden_start = "opacity:0;transform:scale(.65)"
        hidden_end = "opacity:0;transform:scale(1.9)"
        restored = restore_starts[classes[1]]
        light = D(".12") + D(".49") * wave_light((restored - restore_at) / wave_time)
        css.append(render(name, {
            D(0): hidden_start,
            restored: hidden_start,
            restored + 65: f"opacity:{light:.3f};transform:scale(1.20);animation-timing-function:ease-out",
            restored + 195: f"opacity:{light * D('.43'):.3f};transform:scale(1.55);animation-timing-function:ease-out",
            restored + 350: hidden_end,
            duration: hidden_end,
        }, duration))
        css.append(f".{name}{{animation:{name} {duration}ms linear infinite}}")
    links, charge, beats = combo_links(pulses, collections, restore_at, duration)
    css.append(links)
    if collections:
        time, center = min(collections)
        start = first_release(time)
        head_position = coords(position(head_track, start))
        launch = tuple(a + b for a, b in zip(rect_center(head), head_position))
        css.append(pulse_transfer(pulses, "rf-first-transfer", launch, center, start, time, duration, soft=True))
    css.append(collected_glow(pulses, collections, origin, restore_at, duration))
    return "".join(css), charge, collections, beats


def collected_glow(pulses, collections, origin, wave_at, duration):
    lights = ET.Element(SVG + "g", {"class": "rf-collected-lights", "clip-path": "url(#rf-grid-clip)"})
    pulses.insert(0, lights)
    css = [".rf-collected-light{fill:var(--cs);opacity:0}"]
    ordered = sorted(collections)
    arrivals = []
    for index, (eaten, (x, y)) in enumerate(ordered):
        name = f"rf-collected-{index}"
        ET.SubElement(lights, SVG + "circle", {
            "class": f"rf-collected-light {name}", "cx": str(x), "cy": str(y), "r": "1.7",
        })
        dx, dy = origin[0] - x, origin[1] - y
        remaining = len(ordered) - index - 1
        arrival = max(eaten + 32, wave_at - 8 - D(300) * remaining / max(1, len(ordered) - 1))
        arrivals.append(arrival)
        travel = D(105) + min(D(360), distance((x, y), origin) / 2)
        depart = min(arrival - 24, max(eaten + 75, arrival - travel))
        lit = min(eaten + 115, depart)
        home = translate(0, 0)
        target = translate(dx, dy)
        css.append(render(name, {
            D(0): "opacity:0;" + home,
            eaten: "opacity:0;animation-timing-function:ease-out;" + home,
            lit: "opacity:.28;" + home,
            depart: "opacity:.28;animation-timing-function:cubic-bezier(.45,0,.7,1);" + home,
            arrival: "opacity:.56;animation-timing-function:ease-out;" + target,
            arrival + 55: "opacity:0;" + target,
            duration: "opacity:0;" + target,
        }, duration))
        css.append(f".{name}{{animation:{name} {duration}ms linear infinite}}")
    if arrivals:
        ET.SubElement(lights, SVG + "circle", {
            "class": "rf-wave-core", "cx": str(origin[0]), "cy": str(origin[1]), "r": "5",
        })
        core = {
            D(0): "opacity:0;transform:scale(.32)",
            max(D(0), arrivals[0] - 20): "opacity:0;transform:scale(.32)",
        }
        for index, arrival in enumerate(arrivals, 1):
            fraction = D(index) / len(arrivals)
            core[arrival] = f"opacity:{D('.22') + D('.69') * fraction:.3f};transform:scale({D('.38') + D('.91') * fraction:.3f})"
        core[wave_at] = "opacity:1;transform:scale(1.48);animation-timing-function:ease-out"
        core[wave_at + 130] = "opacity:0;transform:scale(2.24)"
        core[duration] = "opacity:0;transform:scale(2.24)"
        css.append(render("rf-wave-core", core, duration))
        css.append(
            ".rf-wave-core{fill:var(--cs);transform-box:fill-box;transform-origin:center;"
            f"animation:rf-wave-core {duration}ms linear infinite}}"
        )
    return "".join(css)


def combo_links(pulses, collections, restore_at, duration):
    combos = ET.Element(SVG + "g", {"class": "rf-combos", "clip-path": "url(#rf-grid-clip)"})
    pulses.insert(0, combos)
    css = [
        ".rf-combo{fill:none;stroke:var(--cs);stroke-width:1.8px;stroke-linecap:round;"
        "stroke-dasharray:1;opacity:0}",
    ]
    ordered = sorted(collections)
    beats = [ordered[0][0]] if ordered else []
    streak = 0
    power = D(1)
    charge = [(ordered[0][0], power)] if ordered else []
    for (before, (x1, y1)), (after, (x2, y2)) in zip(ordered, ordered[1:]):
        if not 0 < after - before <= COMBO_GAP or abs(x2 - x1) + abs(y2 - y1) != CELL_STEP:
            streak = 0
            power = max(D(1), power * D(".72"))
            charge.append((after, power))
            continue
        streak += 1
        beats.append(after)
        power = min(D(5), max(power + D(".78"), D(1 + streak)))
        charge.append((after, power))
        name = f"rf-combo-{len(combos)}"
        ET.SubElement(combos, SVG + "line", {
            "class": f"rf-combo {name}", "x1": str(x1), "y1": str(y1),
            "x2": str(x2), "y2": str(y2), "pathLength": "1",
        })
        start = max(before + (after - before) / 4, after - 115)
        peak = D(".49") + D(".09") * min(streak, 5)
        body = {
            after + 30: f"opacity:{peak};stroke-dashoffset:0",
            after + 190: f"opacity:{peak / 2};stroke-dashoffset:0;animation-timing-function:ease-out",
            after + 460: "opacity:0;stroke-dashoffset:0",
        }
        if after == ordered[-1][0]:
            body = {
                after + 30: f"opacity:{peak};stroke-dashoffset:0",
                restore_at: f"opacity:{peak};stroke-dashoffset:0;animation-timing-function:ease-in",
                restore_at + 165: "opacity:0;stroke-dashoffset:-1",
            }
        css.append(render(name, {
            D(0): "opacity:0;stroke-dashoffset:1",
            start: "opacity:0;stroke-dashoffset:1;animation-timing-function:ease-out",
            **body,
            duration: "opacity:0;stroke-dashoffset:0",
        }, duration))
        thickness = D("1.35") + D(".36") * min(streak, 5)
        css.append(f".{name}{{stroke-width:{thickness}px;animation:{name} {duration}ms linear infinite}}")
        css.append(pulse_transfer(
            combos, f"{name}-transfer", (x1, y1), (x2, y2), start, after, duration
        ))
    return "".join(css), charge, beats


def pulse_returns(beats, count, restore_at):
    # Finish the last return with the last collected light, before the wave expands.
    travel = D(62 * 2 * (count - 1))
    return [(beat + 30, min(beat + 30 + travel, restore_at - 8), D(index) / len(beats))
            for index, beat in enumerate(beats, 1)]


def body_wave(snake, segments, tracks, returns, duration):
    if not returns:
        return ""
    css = [".rf-body-wave{fill:none;stroke:var(--cs);stroke-width:1.6px;opacity:0;"
           "transform-box:fill-box;transform-origin:center}"]
    last = len(segments) - 1
    width = D(160)
    for index, (segment, track) in enumerate(zip(segments, tracks)):
        name = f"rf-body-wave-{index}"
        outline = deepcopy(segment)
        outline.set("class", f"rf-body-wave {name}")
        outline.attrib.pop("opacity", None)
        snake.append(outline)

        # The tail is the turning point. Merge overlapping waves before rendering
        # so a new collection cannot switch off a pulse already in flight.
        peaks = {}
        for start, finish, progress in returns:
            step = (finish - start) / max(1, 2 * last)
            outgoing = start + index * step
            returning = finish - index * step
            peaks[outgoing] = max(peaks.get(outgoing, D(0)), D(".64"))
            peaks[returning] = max(peaks.get(returning, D(0)), D(".64") + D(".32") * progress)
        ordered = sorted(peaks)
        marks = {D(0), duration}
        for peak in peaks:
            marks.update((max(D(0), peak - width), peak, min(duration, peak + width)))
        marks.update((a + b) / 2 for a, b in zip(ordered, ordered[1:]) if b - a < 2 * width)
        frames = {}
        for time in sorted(marks):
            light = max(D(0), max(power * (1 - abs(time - peak) / width) for peak, power in peaks.items()))
            if time in (D(0), duration):
                light = D(0)
            frames[time] = f"opacity:{light:.3f};scale:{1 + light * D('.28'):.3f}"
        css.append(render(name, frames, duration))
        css.append(
            f".{name}{{animation:{track} {duration}ms linear infinite,"
            f"{name} {duration}ms ease-in-out infinite}}"
        )
    return "".join(css)


def first_release(first_cell):
    return max(D(0), first_cell - 155)


def pulse_transfer(layer, name, origin, target, start, arrival, duration, *, soft=False):
    x, y = origin
    dx, dy = (b - a for a, b in zip(origin, target))
    ET.SubElement(layer, SVG + "circle", {
        "class": f"rf-transfer {name}", "cx": str(x), "cy": str(y), "r": "2.8" if soft else "2.15",
    })
    home = translate(0, 0)
    destination = translate(dx, dy)
    mid = (start + arrival) / 2
    css = render(name, {
        D(0): "opacity:0;" + home,
        start: f"opacity:{'.28' if soft else '.12'};animation-timing-function:ease-out;" + home,
        mid: f"opacity:{'.60' if soft else '.87'};" + translate(dx / 2, dy / 2),
        arrival: f"opacity:{'.79' if soft else '.95'};animation-timing-function:ease-out;" + destination,
        arrival + (155 if soft else 95): "opacity:0;" + destination,
        duration: "opacity:0;" + destination,
    }, duration)
    return css + (
        f".{name}{{fill:var(--cs);stroke:#fff;stroke-opacity:.58;stroke-width:.65px;"
        f"animation:{name} {duration}ms linear infinite}}"
    )


def tail_arrival(timeline, first_cell, gap):
    times, lengths = zip(*timeline)
    index = max(0, bisect_right(times, first_cell) - 1)
    target = lengths[index]
    if index + 1 < len(times):
        fraction = (first_cell - times[index]) / (times[index + 1] - times[index])
        target += (lengths[index + 1] - target) * fraction
    target += gap
    index = bisect_left(lengths, target)
    if index >= len(lengths):
        return times[-1]
    if index == 0 or lengths[index] == target:
        return times[index]
    fraction = (target - lengths[index - 1]) / (lengths[index] - lengths[index - 1])
    return times[index - 1] + (times[index] - times[index - 1]) * fraction


def opening_accents(root, head, head_track, tail, tail_track, first_cell, arrival, duration):
    effects = ET.Element(SVG + "g", {
        "class": "rf-effects", "clip-path": "url(#rf-grid-clip)", "aria-hidden": "true",
    })
    snake_layer = root.find(f"{SVG}g[@clip-path]")
    root.insert(list(root).index(snake_layer), effects)
    css = ""
    center = rect_center(head)
    for index, fraction in enumerate((D(".28"), D(".51"), D(".74"))):
        start = first_cell * fraction
        if start < 180:
            continue
        x, y = (a + b for a, b in zip(center, coords(position(head_track, start))))
        name = f"rf-opening-glint-{index}"
        ET.SubElement(effects, SVG + "circle", {
            "class": name, "cx": str(x), "cy": str(y), "r": "4",
        })
        css += render(name, {
            D(0): "opacity:0;transform:scale(.45)",
            start: "opacity:0;transform:scale(.45)",
            start + 55: "opacity:.50;transform:scale(.95);animation-timing-function:ease-out",
            start + 290: "opacity:0;transform:scale(2.2)",
            duration: "opacity:0;transform:scale(2.2)",
        }, duration)
        css += (
            f".{name}{{fill:none;stroke:var(--cs);stroke-width:1px;"
            "transform-box:fill-box;transform-origin:center;"
            f"animation:{name} {duration}ms linear infinite}}"
        )
    x, y = (
        a + b for a, b in zip(center, coords(position(head_track, first_cell).split(";", 1)[0]))
    )
    # The first ring fires on contact and the softer echo overlaps the arrival of the tail.
    for index, start in enumerate((first_cell, max(first_cell + 70, arrival - 60))):
        name = f"rf-first-ring-{index}"
        ET.SubElement(effects, SVG + "circle", {
            "class": name, "cx": str(x), "cy": str(y), "r": "6",
        })
        css += render(name, {
            D(0): "opacity:0;transform:scale(.6)",
            start: "opacity:0;transform:scale(.6)",
            start + 48: f"opacity:{'.60' if index == 0 else '.30'};transform:scale(1.1);animation-timing-function:ease-out",
            start + 320: "opacity:0;transform:scale(2.25)",
            duration: "opacity:0;transform:scale(2.25)",
        }, duration)
        css += (
            f".{name}{{fill:none;stroke:var(--cs);stroke-width:1.1px;"
            "transform-box:fill-box;transform-origin:center;"
            f"animation:{name} {duration}ms linear infinite}}"
        )
    return css


def sample_opening(track, until):
    points = sorted(track.items())
    for (start, before), (end, after) in zip(points, points[1:]):
        if start >= until:
            break
        a, b = coords(before), coords(after.split(";", 1)[0])
        steps = max(1, int(distance(a, b) / 6) + 1)
        for index in range(steps):
            fraction = D(index) / steps
            yield start + (end - start) * fraction, tuple(
                x + (y - x) * fraction for x, y in zip(a, b)
            )


def distance(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b)).sqrt()


def bar_retraction(root, restore_at, reset):
    """Retract the filled bar from the right edge, one color at a time."""
    bars = sorted(
        (D(rect.get("x")), D(rect.get("width")), rect.get("class").split()[1])
        for rect in root.iter(SVG + "rect") if rect.get("class", "").startswith("u ")
    )
    total = sum(width for _, width, _ in bars)
    cursor = restore_at
    windows = {}
    for _, width, name in reversed(bars):
        finish = cursor + (reset - restore_at) * width / total
        windows[name] = cursor, min(reset, finish)
        cursor = finish
    return windows


def pulse_route(head, head_track, collections, origin, end, duration):
    """Keep the travelling glow on the head's route, passing through each collected cell."""
    center = rect_center(head)
    anchors = {time: point for time, point in collections}
    anchors[end] = origin
    times = sorted(anchors)
    corrections = {}
    for time, point in anchors.items():
        offset = coords(position(head_track, time))
        corrections[time] = tuple(p - c - delta for p, c, delta in zip(point, center, offset))
    steps = sorted(set(times) | {time for time in head_track if times[0] <= time < end})
    path = {}
    for time in steps:
        if time in anchors:
            path[time] = translate(*(p - c for p, c in zip(anchors[time], center)))
            continue
        right = bisect_left(times, time)
        before, after = times[right - 1:right + 1]
        fraction = (time - before) / (after - before)
        offset = coords(position(head_track, time))
        point = tuple(o + a + (b - a) * fraction
                      for o, a, b in zip(offset, corrections[before], corrections[after]))
        path[time] = translate(*point)
    path[D(0)] = path[times[0]]
    path[duration] = path[end]
    return path


def combo_handoff(root, head, head_track, charge, collections, origin, end, restore_at, duration, returns):
    if not charge:
        return ""
    effects = root.find(f"{SVG}g[@class='rf-effects']")
    carrier = ET.SubElement(effects, SVG + "g", {"class": "rf-combo-carrier"})
    x, y = rect_center(head)
    ET.SubElement(carrier, SVG + "circle", {
        "class": "rf-combo-charge", "cx": str(x), "cy": str(y), "r": "8",
    })
    path = pulse_route(head, head_track, collections, origin, end, duration)
    css = render("rf-combo-carrier", path, duration)
    css += f".rf-combo-carrier{{animation:rf-combo-carrier {duration}ms linear infinite}}"
    charge_frames = {
        D(0): "opacity:0;transform:scale(.8)",
        restore_at: "opacity:.90;transform:scale(.67);animation-timing-function:ease-out",
        restore_at + 145: "opacity:0;transform:scale(1.8)",
        duration: "opacity:0;transform:scale(1.8)",
    }
    marks = list(dict(charge).items())
    previous = D(".24")
    start = marks[0][0]
    charge_frames[max(D(0), start - 30)] = "opacity:0;transform:scale(.8)"
    for index, (time, power) in enumerate(marks):
        next_mark = marks[index + 1][0] if index + 1 < len(marks) else restore_at
        peak = time + min(D(58), (next_mark - time) / 2)
        progress = D(index + 1) / len(marks)
        low = D(".24") + D(".27") * progress
        high = min(D(".98"), low + D(".10") + D(".075") * power)
        charge_frames[time] = f"opacity:{previous:.3f};transform:scale(.92)"
        charge_frames[peak] = f"opacity:{high:.3f};transform:scale(1.22);animation-timing-function:ease-out"
        if peak + 135 < next_mark:
            charge_frames[peak + 135] = f"opacity:{low:.3f};transform:scale(1)"
        previous = low
    css += render("rf-combo-charge", charge_frames, duration)
    css += (
        ".rf-combo-charge{fill:none;stroke:var(--cs);stroke-width:2.5px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-combo-charge {duration}ms linear infinite}}"
    )
    if returns:
        ET.SubElement(carrier, SVG + "circle", {
            "class": "rf-return-energy", "cx": str(x), "cy": str(y), "r": "9.3",
        })
        energy = {D(0): "opacity:0;transform:scale(.8)"}
        energy[returns[0][0]] = "opacity:0;transform:scale(.8)"
        for index, (_, finish, progress) in enumerate(returns):
            next_beat = returns[index + 1][1] if index + 1 < len(returns) else restore_at
            peak = D(".24") + D(".60") * progress
            energy[finish] = f"opacity:{peak:.3f};transform:scale(1.1)"
            if finish + 145 < next_beat:
                energy[finish + 145] = f"opacity:{peak * D('.52'):.3f};transform:scale(.92)"
        energy[restore_at] = "opacity:.94;transform:scale(.74);animation-timing-function:ease-out"
        energy[restore_at + 155] = "opacity:0;transform:scale(2.15)"
        energy[duration] = "opacity:0;transform:scale(2.15)"
        css += render("rf-return-energy", energy, duration)
        css += (
            ".rf-return-energy{fill:none;stroke:var(--cs);stroke-width:1.5px;"
            "transform-box:fill-box;transform-origin:center;"
            f"animation:rf-return-energy {duration}ms ease-in-out infinite}}"
        )
    return css


def completion_flash(root, origin, radius, end, restore_at, wave_time, duration, combo_count, front):
    effects = root.find(f"{SVG}g[@class='rf-effects']")
    x, y = origin
    css = []
    strength = D(combo_count) / (combo_count + 6)
    intensity = D(".62") + D(".38") * strength
    for index, delay in enumerate((0, 42)):
        peak = intensity if index == 0 else intensity * D(".54")
        name = f"rf-final-ring-{index}"
        start = restore_at + delay
        finish = start + wave_time
        ET.SubElement(effects, SVG + "circle", {
            "class": f"rf-final-ring {name}", "cx": str(x), "cy": str(y),
            "r": "1", "vector-effect": "non-scaling-stroke",
        })
        rings = {
            D(0): "opacity:0;transform:scale(0)",
            start: "opacity:0;transform:scale(0)",
            finish + 220: f"opacity:0;transform:scale({radius + 45})",
            duration: f"opacity:0;transform:scale({radius + 45})",
        }
        for progress, size in sorted(front.items()):
            if not progress:
                continue
            light = peak * wave_light(progress)
            rings[start + wave_time * progress] = f"opacity:{light:.4f};transform:scale({size})"
        # Keep the launch visible even when the next contribution is far away.
        first = min(value for value in front if value > 0)
        launch = min(first / 2, D(60) / wave_time)
        rings[start + wave_time * launch] = f"opacity:{peak:.4f};transform:scale({front[first] * launch / first})"
        css.append(render(name, rings, duration))
        css.append(f".{name}{{animation:{name} {duration}ms linear infinite}}")
    css.append(
        f".rf-final-ring{{fill:none;stroke:var(--cs);stroke-width:{D('1.65') + D('2.45') * strength:.3f}px;"
        "transform-box:fill-box;transform-origin:center}"
    )

    for index, (dx, dy) in enumerate(((-22, -9), (-16, 13), (-3, -22), (6, 19), (17, -14), (23, 5))):
        name = f"rf-final-spark-{index}"
        ET.SubElement(effects, SVG + "rect", {
            "class": name, "x": str(x - 1), "y": str(y - 1),
            "width": "2", "height": "2", "rx": ".5", "fill": "var(--cs)",
        })
        css.append(render(name, {
            D(0): "opacity:0;" + translate(0, 0),
            end: "opacity:0;" + translate(0, 0),
            end + 46: "opacity:.85;animation-timing-function:ease-out;" + translate(D(dx) / 4, D(dy) / 4),
            end + 300: "opacity:0;" + translate(dx, dy),
            duration: "opacity:0;" + translate(dx, dy),
        }, duration))
        css.append(f".{name}{{animation:{name} {duration}ms linear infinite}}")
    return "".join(css)


def continuous_restart(root, route, timeline, gap, wall_point, formation, updated, first_cell, arrival, end, impact, duration):
    effects = root.find(f"{SVG}g[@class='rf-effects']")
    finish = arrival + 220
    x, y = wall_point
    # The opening pose is above the grid, inside the SVG viewBox.
    # Only the travelling light and its wake need this extra vertical room.
    restart = ET.Element(SVG + "g", {"class": "rf-restart"})
    root.insert(list(root).index(effects) + 1, restart)
    wake = ET.SubElement(restart, SVG + "g", {"class": "rf-wake"})
    carrier = ET.SubElement(restart, SVG + "g", {"class": "rf-loop-carrier"})
    light = ET.SubElement(carrier, SVG + "g", {"class": "rf-loop-light"})
    ET.SubElement(light, SVG + "circle", {
        "class": "rf-loop-aura", "cx": str(x), "cy": str(y), "r": "6.4",
    })
    ET.SubElement(light, SVG + "circle", {"cx": str(x), "cy": str(y), "r": "4"})

    def local(segment, value):
        return tuple(offset + base - source
                     for offset, base, source in zip(coords(value), rect_center(segment), wall_point))

    _, tail, tail_track = formation[0]
    path = {D(0): translate(*local(tail, updated[tail_track][D(0)]))}
    # Sample between each pair of moving segments. Smoothstep makes the
    # travelling light match the segment velocity at both ends of every pass.
    for (start, rear, rear_track), (stop, front, front_track) in zip(formation, formation[1:]):
        for step in range(1, 9):
            fraction = D(step) / 8
            time = start + (stop - start) * fraction
            blend = fraction**2 * (3 - 2 * fraction)
            a = local(rear, position(updated[rear_track], time))
            b = local(front, position(updated[front_track], time))
            path[time] = translate(*(x + (y - x) * blend for x, y in zip(a, b)))
    dx, dy = coords(path[D(0)])
    start = translate(dx, dy)
    head_time, head, head_track = formation[-1]
    path.update({
        time: translate(*local(head, value))
        for time, value in updated[head_track].items() if head_time < time < finish
    })
    at_finish = translate(*local(head, position(updated[head_track], finish)))
    path[finish] = at_finish + ";animation-timing-function:steps(1,end)"
    # Pin the halo to the actual tail, then pass it along the body to the wall.
    path[end] = translate(*local(tail, position(updated[tail_track], end)))
    path.update({
        time: translate(*local(tail, value.split(";", 1)[0]))
        for time, value in updated[tail_track].items() if end < time <= impact
    })
    departure = impact + 210
    for offset, segment, track in formation[1:]:
        point = local(segment, updated[track][impact].split(";", 1)[0])
        path[impact + 210 * offset / head_time] = translate(*point)

    # Match the upward arrival, then ease horizontally into the opening pose.
    for step in range(1, 61):
        fraction = D(step) / 60
        t = fraction * fraction * (3 - 2 * fraction)
        u = 1 - t
        x = dx * t + 3 * u * t**2 * 8
        y = -3 * u**2 * t * 8 + t*t * (3 - 2*t) * dy
        path[departure + (duration - departure) * fraction] = translate(x, y)
    path[duration] = start
    css = render("rf-loop-carrier", path, duration)
    css += f".rf-loop-carrier{{animation:rf-loop-carrier {duration}ms linear infinite}}"

    css += continuous_trail(wake, route, timeline, gap, wall_point, path, first_cell, end, impact, duration)

    # A diffuse core sits under the ring and follows the very same carrier.
    core = ET.Element(SVG + "circle", {
        "class": "rf-return-core", "cx": str(wall_point[0]), "cy": str(wall_point[1]),
        "r": "5.4", "fill": "var(--cs)",
    })
    carrier.insert(0, core)
    glow = "opacity:.52"
    energy = {
        D(0): glow, head_time + 175: "opacity:0", end: "opacity:0",
        end + 150: f"opacity:{wave_light(D(1))};animation-timing-function:ease-in-out",
        impact: "opacity:.32;animation-timing-function:ease-in-out",
        departure: "opacity:.46;animation-timing-function:ease-in-out",
        duration - 105: glow, duration: glow,
    }
    for offset, _, _ in formation:
        remaining = 1 - offset / head_time
        energy[offset] = f"opacity:{D('.52') * remaining:.5f};animation-timing-function:ease-in-out"
    css += render("rf-return-core", energy, duration)
    css += f".rf-return-core{{animation:rf-return-core {duration}ms linear infinite}}"

    seam = "opacity:.64;transform:scale(1)"
    css += render("rf-loop-light", {
        D(0): seam,
        D(130): "opacity:.66;transform:scale(1.04);animation-timing-function:ease-out",
        D(430): "opacity:.38;transform:scale(.95);animation-timing-function:ease-out",
        first_cell: "opacity:.34;transform:scale(.91);animation-timing-function:ease-out",
        arrival: "opacity:.56;transform:scale(1.18);animation-timing-function:ease-out",
        finish: "opacity:0;transform:scale(1.6)",
        end: "opacity:0;transform:scale(1.55);animation-timing-function:ease-out",
        end + 90: "opacity:.72;transform:scale(1.29);animation-timing-function:ease-out",
        impact: "opacity:.54;transform:scale(1.12);animation-timing-function:ease-out",
        impact + 58: "opacity:.73;transform:scale(1.13);animation-timing-function:ease-in-out",
        duration - 175: "opacity:.68;transform:scale(1.04)",
        duration: seam,
    }, duration)
    return css + (
        ".rf-loop-light{fill:none;stroke:var(--cs);stroke-width:1.35px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-loop-light {duration}ms linear infinite}}"
        ".rf-loop-aura{stroke-width:2.4px;stroke-opacity:.26}"
    )


def tail_spread(snake, segments, tracks, handoff, first_cell, arrival, duration):
    css = [".rf-tail-spread{fill:none;stroke:var(--cs);stroke-width:1.4px}"]
    for index, (segment, track) in enumerate(zip(reversed(segments), reversed(tracks))):
        name = f"rf-tail-spread-{index}"
        clone = deepcopy(segment)
        clone.set("class", f"rf-tail-spread {name}")
        clone.attrib.pop("opacity", None)
        snake.append(clone)
        start = handoff - 70 + 95 * index
        peak = D(".53") + D(".08") * min(index, 4)
        carry = D(".14") + D(".05") * min(index, 4)
        css.append(render(name, {
            D(0): "opacity:0",
            start: "opacity:0;animation-timing-function:ease-out",
            start + 105: f"opacity:{peak};animation-timing-function:ease-in-out",
            start + 340: f"opacity:{carry}",
            max(start + 340, first_cell): f"opacity:{carry};animation-timing-function:ease-out",
            max(start + 435, arrival): f"opacity:{carry + D('.12')};animation-timing-function:ease-out",
            max(start + 650, arrival + 215): "opacity:0",
            duration: "opacity:0",
        }, duration))
        css.append(
            f".{name}{{animation:{track} {duration}ms linear infinite,{name} {duration}ms linear infinite}}"
        )
    return "".join(css)


def head_focus(snake, head, track, formed_at, first_cell, duration):
    release = first_release(first_cell)
    gather = min(formed_at + 60, release - 90)
    if gather < 0:
        return ""
    carrier = ET.SubElement(snake, SVG + "g", {"class": "rf-head-focus-carrier", "aria-hidden": "true"})
    x, y = rect_center(head)
    ET.SubElement(carrier, SVG + "circle", {
        "class": "rf-head-focus", "cx": str(x), "cy": str(y), "r": "5.4",
    })
    css = render("rf-head-focus", {
        D(0): "opacity:0;transform:scale(1.25)",
        gather: "opacity:.18;transform:scale(1.19);animation-timing-function:ease-out",
        min(gather + 160, release - 36): "opacity:.66;transform:scale(.88)",
        release: "opacity:.48;transform:scale(.62);animation-timing-function:ease-in-out",
        first_cell - 35: "opacity:0;transform:scale(.36)",
        duration: "opacity:0;transform:scale(.36)",
    }, duration)
    return css + (
        f".rf-head-focus-carrier{{animation:{track} {duration}ms linear infinite}}"
        ".rf-head-focus{fill:none;stroke:#fff;stroke-width:1.05px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-head-focus {duration}ms linear infinite}}"
    )


def trail_feed(first_cell, end, impact, duration, points, lengths, advances):
    # A bend shortens the chord across the last 24 px of the wake.
    # Sample by arc length so collecting slowly never dims a corner.
    def point_at(target):
        index = bisect_right(lengths, target) - 1
        if index == len(points) - 1:
            return points[index]
        fraction = (target - lengths[index]) / (lengths[index + 1] - lengths[index])
        return tuple(a + (b - a) * fraction for a, b in zip(points[index], points[index + 1]))

    seam = "stroke-opacity:.85"
    frames = {
        D(0): seam, D(420): "stroke-opacity:.91",
        first_cell: "stroke-opacity:.97", end: "stroke-opacity:.97",
        end + 90: "stroke-opacity:1", impact: "stroke-opacity:.91",
        impact + 90: "stroke-opacity:1", duration - 175: seam, duration: seam,
    }
    for time, advance in advances.items():
        if not 420 < time < end or advance < 24:
            continue
        chord = distance(point_at(advance - 24), point_at(advance))
        bend = min(D(1), max(D(0), (24 - chord) / 6))
        base = D(".97") if time >= first_cell else D(".91")
        frames[time] = f"stroke-opacity:{base + (1 - base) * bend:.4f}"
    return render("rf-trail-feed", frames, duration)


def spawn_halo(root, head, head_track, tail, tail_track, clip, first_cell, duration):
    effects = root.find(f"{SVG}g[@class='rf-effects']")
    center = rect_center(head)
    top = D(clip.get("y"))
    entry = next(
        ((time, center[0] + point[0]) for time, point in sample_opening(head_track, first_cell)
         if center[1] + point[1] >= top),
        None,
    )
    if entry is None:
        return "", D(155)
    time, x = entry
    y = top + 4
    tail_center = rect_center(tail)
    tail_entry = next(
        (time for time, point in sample_opening(tail_track, first_cell)
         if tail_center[1] + point[1] >= top + 2),
        time + 260,
    )
    handoff = max(time + 260, tail_entry)
    tail_x, tail_y = (
        base + offset for base, offset in zip(tail_center, coords(position(tail_track, handoff)))
    )
    dx, dy = tail_x - x, tail_y - y
    ET.SubElement(effects, SVG + "ellipse", {
        "class": "rf-spawn-halo", "cx": str(x), "cy": str(y), "rx": "9", "ry": "4",
    })
    seam = "opacity:0;transform:scale(.68)"
    target = translate(dx, dy).split(":", 1)[1]
    css = render("rf-spawn-halo", {
        D(0): seam,
        time / 2: seam + ";animation-timing-function:ease-in-out",
        time + 45: "opacity:.67;transform:scale(1.14);animation-timing-function:ease-in-out",
        handoff - 80: (
            f"opacity:.60;{translate(dx * D('.62'), dy * D('.62'))} scale(.72);"
            "animation-timing-function:ease-out"
        ),
        handoff: f"opacity:.52;transform:{target} scale(.49);animation-timing-function:ease-out",
        handoff + 115: f"opacity:0;transform:{target} scale(.36)",
        duration: seam,
    }, duration)
    return css + (
        ".rf-spawn-halo{fill:none;stroke:var(--cs);stroke-width:1.35px;"
        "transform-box:fill-box;transform-origin:center;"
        f"animation:rf-spawn-halo {duration}ms linear infinite}}"
    ), handoff


def respawn_body(snake, formation, burst, duration):
    css = [".rf-formation-ring{fill:var(--cs);fill-opacity:.34;stroke:var(--cs);stroke-width:1.25px}"]
    for index, (start, segment, track) in enumerate(formation):
        name = f"rf-respawn-{index}"
        segment.set("class", f"{segment.get('class')} {name}")
        strength = D(segment.get("opacity", "1"))
        seam = "opacity:0;scale:.68"
        css.append(render(name, {
            D(0): seam,
            start: seam + ";animation-timing-function:ease-out",
            start + 105: f"opacity:{strength * D('.78')};scale:1.018;animation-timing-function:ease-in-out",
            start + 210: f"opacity:{strength};scale:1",
            burst + 210: f"opacity:{strength};scale:1;animation-timing-function:steps(1,end)",
            duration - 165: seam,
            duration: seam,
        }, duration))
        css.append(
            f".{name}{{transform-box:fill-box;transform-origin:center;"
            f"animation:{track} {duration}ms linear infinite,{name} {duration}ms linear infinite}}"
        )
        ring = f"rf-formation-ring-{index}"
        outline = deepcopy(segment)
        outline.set("class", f"rf-formation-ring {ring}")
        outline.attrib.pop("opacity", None)
        snake.append(outline)
        css.append(render(ring, {
            D(0): "opacity:0;scale:.72",
            start: "opacity:0;scale:.72;animation-timing-function:ease-out",
            start + 85: "opacity:.60;scale:1.02;animation-timing-function:ease-in-out",
            start + 255: "opacity:0;scale:1.16",
            duration: "opacity:0;scale:.72",
        }, duration))
        css.append(
            f".{ring}{{transform-box:fill-box;transform-origin:center;"
            f"animation:{track} {duration}ms linear infinite,{ring} {duration}ms linear infinite}}"
        )
    return "".join(css)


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
    first_cell = min(
        (time for name in consumed for time, value in frames[name].items() if value == "fill:var(--ce)"),
        default=D(240),
    )
    end = max(max(time for time in frames[name] if time < original) for name in consumed)
    frames, end, original = slow_collection(frames, tracks[0], first_cell, end, original)
    _, snake = clipped_group(root, cells, segments)
    clip = root.find(f"{SVG}defs/{SVG}clipPath/{SVG}rect")
    frames[tracks[0]] = inside_calendar(frames[tracks[0]], clip, end)
    frames[tracks[0]] = trace_pickups(frames[tracks[0]], cells, frames, clip, segments[0], end, len(segments))
    path, impact, center_x, wall = return_path(frames[tracks[0]], segments[0], clip, end)
    rounded_path = round_corners({end: position(frames[tracks[0]], end), **path})
    burst = impact + BURST_DELAY
    restore_at = end + 90
    wave_time = max(D(MIN_WAVE_TIME), (burst - restore_at + 180) * D(".80"))
    reset = restore_at + wave_time + RESTORE
    duration = reset + REAPPEAR
    head_at_end = tuple(a + b for a, b in zip(rect_center(segments[0]), coords(position(frames[tracks[0]], end))))
    last_cells = (
        tuple(D(cell.get(axis)) + D(CELL_SIZE) / 2 for axis in ("x", "y"))
        for cell in cells
        if len(cell.get("class", "").split()) > 1 and end in frames[cell.get("class").split()[1]]
    )
    origin = min(last_cells, key=lambda point: distance(head_at_end, point), default=head_at_end)
    # A sparse calendar can have months of empty cells before the first blue one.
    # Stop the wave just past the farthest colored cell, instead of the viewport edge.
    radius = max(distance(origin, contribution_center(cell)) for cell in cells
                 if len(cell.get("class").split()) > 1) + CELL_SIZE
    head_track = movement(round_corners(frames[tracks[0]]), rounded_path, end, impact, reset, duration)
    route, timeline, gaps = shared_route(head_track, frames, tracks, segments, impact)
    arrival = tail_arrival(timeline, first_cell, gaps[-1])
    restore_starts, front = restore_sequence(cells, origin, radius, restore_at, wave_time)
    bar_windows = bar_retraction(root, restore_at, reset)

    updated = {tracks[0]: head_track}
    for name, segment, gap in zip(tracks[1:], segments[1:], gaps[1:]):
        updated[name] = follow_route(route, timeline, gap, segment, impact, reset, duration)
    for name, track in frames.items():
        if name in updated:
            continue
        if name in consumed:
            start = restore_starts[name]
            updated[name] = restore(track, end, start, start + RESTORE, duration, track[min(track)])
        elif name.startswith("u"):
            begin, finish = bar_windows[name]
            updated[name] = restore(track, end, begin, finish, duration, "transform:scale(0,1)")
            updated[name][begin] = updated[name][begin].split(";", 1)[0]
        else:
            raise ValueError(f"Unrecognized animation track: {name}")

    css = KEYFRAMES.sub(lambda match: render(match[1], updated[match[1]], duration), source)
    css = DURATION.sub(lambda match: f"{match[1]}{duration}ms", css)
    formation = [(D(index * RESPAWN_STEP), segment, name)
                 for index, (segment, name) in enumerate(zip(reversed(segments), reversed(tracks)))]
    close_at = max(formation[-1][0] + 160, min(first_cell, D(480)))
    css += reentry_clip(clip, tracks, frames, segments, close_at, impact, reset, duration)

    tail = segments[-1]

    css += render("rf-fade", {
        D(0): "opacity:0;animation-timing-function:ease-in-out",
        D(125): "opacity:.57;animation-timing-function:ease-out",
        D(265): "opacity:1",
        impact - 35: "opacity:1;animation-timing-function:ease-out",
        burst + 210: "opacity:0",
        duration: "opacity:0",
    }, duration)
    css += f".rf-snake{{animation:rf-fade {duration}ms linear infinite}}"
    for index, segment in enumerate(segments[1:], 1):
        opacity = D(1) - D(".38") * index / max(1, len(segments) - 1)
        segment.set("opacity", f"{opacity:.3f}")
    segments[0].set("class", f"{segments[0].get('class')} rf-head")
    css += ".rf-head{stroke:#fff;stroke-opacity:.54;stroke-width:1.05px}"
    css += respawn_body(snake, formation, burst, duration)
    pulses, charge, collections, beats = contribution_pulses(
        root, cells, frames, restore_starts, segments[0], head_track,
        first_cell, end, origin, restore_at, wave_time, duration
    )
    css += pulses
    returns = pulse_returns(beats, len(segments), restore_at)
    css += body_wave(snake, segments, tracks, returns, duration)
    css += opening_accents(
        root, segments[0], head_track, tail, updated[tracks[-1]], first_cell, arrival, duration
    )
    spawn, handoff = spawn_halo(root, segments[0], head_track, tail, updated[tracks[-1]], clip, first_cell, duration)
    css += spawn
    css += combo_handoff(root, segments[0], head_track, charge, collections, origin, end, restore_at, duration, returns)
    css += completion_flash(root, origin, radius, end, restore_at, wave_time, duration, max(0, len(beats) - 1), front)
    css += combo_glow(beats, restore_at, wave_time, formation, duration)
    css += continuous_restart(
        root, route, timeline, gaps[-1], (center_x, wall + 5), formation, updated, first_cell, arrival, end, impact, duration
    )
    css += tail_spread(snake, segments, tracks, handoff, first_cell, arrival, duration)
    css += head_focus(snake, segments[0], tracks[0], formation[-1][0], first_cell, duration)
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
