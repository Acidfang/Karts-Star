from math import hypot, isfinite
from statistics import median
from uuid import UUID


def build_walk_draft(payload):
    """Convert a bounded, relative-metre traverse into an editable closed loop."""
    capture = payload.get("capture")
    samples = payload.get("samples")
    method = payload.get("method")
    if (not isinstance(capture, str) or not isinstance(samples, list) or not 8 <= len(samples) <= 1800
            or method not in ("gps", "indoor")):
        raise ValueError("Walk a complete loop before sending a track draft.")
    capture = str(UUID(capture))
    points, labels, accuracy = [], {}, []
    for index, sample in enumerate(samples):
        if not isinstance(sample, list) or len(sample) != 4:
            raise ValueError("Invalid walk sample.")
        x, y, error, label = sample
        if (any(type(value) not in (int, float) or abs(value) > 5000 or not isfinite(value)
                for value in (x, y, error)) or not 0 <= error <= 20
                or label not in ("", "coil", "pit")):
            raise ValueError("Invalid walk sample.")
        points.append((x, y))
        if error:
            accuracy.append(error)
        if label:
            labels[index] = label
    if len(labels) > 30:
        raise ValueError("Record up to 30 coil and pit markers per walk.")
    distances = [0.0]
    for (x, y), (nx, ny) in zip(points, points[1:]):
        step = hypot(nx - x, ny - y)
        if step > 25:
            raise ValueError("The recording has a gap. Walk the loop again with the helper open.")
        distances.append(distances[-1] + step)
    length = distances[-1]
    x0, y0 = points[0]
    dx, dy = points[-1][0] - x0, points[-1][1] - y0
    gap = hypot(dx, dy)
    if length < 18 or gap > min(25, length * (0.25 if method == "indoor" else 0.18)):
        raise ValueError("Start and finish at the same coil after walking a full loop.")
    # Spread the measured closure error along the walk rather than adding a false straight.
    corrected = [(x - dx * d / length, y - dy * d / length) for (x, y), d in zip(points, distances)]
    spacing = max(0.8, length / 210, median(accuracy) * 0.38 if accuracy else 0)
    selected = [0]
    for index in range(1, len(corrected) - 1):
        if hypot(*(a - b for a, b in zip(corrected[index], corrected[0]))) < spacing * 0.5:
            continue
        if hypot(*(a - b for a, b in zip(corrected[index], corrected[selected[-1]]))) >= spacing:
            selected.append(index)
    while len(selected) > 3 and hypot(corrected[selected[-1]][0] - corrected[0][0],
                                       corrected[selected[-1]][1] - corrected[0][1]) < spacing:
        selected.pop()
    if not 3 <= len(selected) <= 250:
        raise ValueError("The walk did not produce a usable track outline.")
    xs, ys = zip(*(corrected[index] for index in selected))
    left, bottom = min(xs) - 4, min(ys) - 4
    width, height = round(max(xs) - left + 4, 2), round(max(ys) - bottom + 4, 2)
    if min(width, height) < 11 or not 0.05 <= width / height <= 20:
        raise ValueError("The walk did not cover enough of the track footprint.")

    def normalize(index):
        x, y = corrected[index]
        return ((x - left) / width, 1 - (y - bottom) / height)

    coils = ["Start / Finish"] + [""] * (len(selected) - 1)
    pits = []
    for index, label in labels.items():
        x, y = normalize(index)
        if label == "coil":
            slot = min(range(len(selected)), key=lambda pos: hypot(*(a - b for a, b in
                       zip(corrected[index], corrected[selected[pos]]))))
            if not coils[slot]:
                coils[slot] = f"Coil {sum(bool(coil) for coil in coils) + 1}"
        else:
            w, h = 4 / width, 3 / height
            pits.append({"name": f"Pit {len(pits) + 1}", "x": min(1 - w, max(0, x - w / 2)),
                         "y": min(1 - h, max(0, y - h / 2)), "length": w, "width": h})
    return capture, {"points": [normalize(index) for index in selected], "width": width, "height": height,
                     "coils": coils, "pits": pits, "method": method, "gap": round(gap, 1),
                     "accuracy": round(median(accuracy), 1) if accuracy else None}
