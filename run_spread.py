"""
run_spread.py  (Viewer/ — Inter-Run-Streuung des Geschwindigkeitsfelds)
─────────────
Wie stark unterscheidet sich das rekonstruierte Feld zwischen mehreren Runs?
Pro Gitterpunkt des Zielgitters:

    n_runs      Anzahl Runs mit einem Wert an diesem Punkt (Punkte außerhalb
                eines Run-Gitters zählen nicht — es wird nie extrapoliert)
    spread      (σx, σy, σz), σ_c = Stichproben-Std (ddof=1) der Run-
                MITTELWERTE der Komponente c über diese Runs [km/s]; NaN bei
                n_runs < 2. Der Viewer bildet |σ| = √(σx² + σy² + σz²).

Drei Varianten (GROUPS): alle Runs, nur die neue Pipeline (Claude-Runs) und
nur die alte (Taurus-Runs) — jede mit eigenem n_runs, damit sich die Streuung
INNERHALB jeder Pipeline getrennt von der zwischen ihnen ansehen lässt.

Alle Felder im ROHEN heliozentrischen Frame (ohne v_ref-Abzug — v_ref ist pro
Run verschieden). Systematische Robustheits-Kennzahl über handverlesene Runs,
KEIN Konfidenzintervall.

    python run_spread.py            (beliebiges Python mit numpy + scipy)
    python run_spread.py --selftest (prüft nur die Formel)

Ergebnis: saves/values/run_spread.npz — export_vectorfield.py hängt es an den
Datensatz, dessen Gitter es trifft (Voxel-Spalten spread[_new|_old]_x/y/z +
n_runs[_new|_old]).

Die Runs werden mit dem Code IHRER Pipeline geladen (eigene Venv): pro Run
startet das Skript sich selbst im Modus `--dump <T|C> <run>` mit der passenden
Venv, der Mittelwert + Geometrie nach saves/fields/<T|C>_<run>.npz schreibt.
Der Cache wird neu erzeugt, sobald last.pkl neuer ist (oder mit --refresh).
Taurus-Runs: Gitter aus Parameters/<run>.py; Claude-Runs: parameters_used.txt.
"""

# ── Auswahl (händisch) ─────────────────────────────────────────────────────────
CLAUDE_RUNS = [
    "final_test", "peculiar_inference", "sigma_no_noise", "test_constant",
    "test_no_sigma", "test_no_sigma_seed", "test_no_sigma_seed2", "test_run",
    "test_with_sigma", "test_with_sigma_and_rv",
]
TAURUS_RUNS = [
    "final_test", "final_test_ruwe", "new_final_test", "ruwe_test",
    "semi_final_test", "sigma_int05", "test_new_param",
]
# Zielgitter = Gitter dieses Runs (Claude-Gitter; die alten Versionen werden
# nicht mehr aktualisiert). Der Export nutzt die Datei nur für Datensätze mit
# GENAU diesem Gitter.
TARGET = ("C", "test_no_sigma")
# Weicht die Schrittweite eines Runs um mehr als diesen Faktor vom Zielgitter
# ab, bricht das Skript ab — dann erst glätten (und entscheiden, wie).
MAX_SPACING_RATIO = 1.5
# Varianten: Name → Pipeline-Tags, deren Runs eingehen. Eine Variante ohne
# (mindestens 2) Runs entfällt einfach.
GROUPS = {"all": ("C", "T"), "new": ("C",), "old": ("T",)}

import os
import subprocess
import sys
from pathlib import Path

import numpy as np

VIEWER_DIR = Path(__file__).resolve().parent
WORKSPACE  = VIEWER_DIR.parent
REPOS = {
    "T": (WORKSPACE / "TaurusVelocityField", WORKSPACE / "TaurusVelocityField/.venv/bin/python"),
    "C": (WORKSPACE / "ClaudeVelocityField", WORKSPACE / "ClaudeVelocityField/.venv/bin/python"),
}
CACHE_DIR = VIEWER_DIR / "saves" / "fields"
OUTPUT    = VIEWER_DIR / "saves" / "values" / "run_spread.npz"


# ── Formel (rein numpy, --selftest prüft sie) ──────────────────────────────────
def spread(means):
    """means: (R, 3, N) Run-Mittelwerte, NaN = Run hat dort keinen Wert.
    → (n_runs (N,) int, σ (3, N) je Komponente, NaN bei n_runs < 2)."""
    means = np.asarray(means, dtype=float)
    valid = np.all(np.isfinite(means), axis=1)                    # (R, N)
    n = valid.sum(axis=0)
    m = np.where(valid[:, None, :], means, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        mu  = np.nansum(m, axis=0) / n                            # (3, N)
        ss  = np.nansum((m - mu) ** 2, axis=0)                    # (3, N)
        var = ss / (n - 1)                                        # ddof=1
    out = np.sqrt(var)
    out[:, n < 2] = np.nan
    return n.astype(np.int16), out


def _selftest():
    a = np.array([[1., 2., 3.], [0., 0., 0.], [5., 5., 5.]])      # 3 Runs, 1 Punkt …
    means = np.stack([np.full((3, 4), np.nan) for _ in range(3)])
    means[:, 0, 0] = a[:, 0]; means[:, 1, 0] = a[:, 1]; means[:, 2, 0] = a[:, 2]
    means[:2, :, 1] = [[1, 1, 1], [3, 3, 3]]                     # 2 Runs
    means[0, :, 2] = [7, 7, 7]                                   # 1 Run
    means[0, :, 3] = [1, 1, 1]; means[1, 0, 3] = 9               # Run 2 unvollständig → zählt nicht
    n, s = spread(means)
    ref0 = [np.std(a[:, c], ddof=1) for c in range(3)]
    ref1 = np.std([1, 3], ddof=1)
    ok = (list(n) == [3, 2, 1, 1] and np.allclose(s[:, 0], ref0) and np.allclose(s[:, 1], ref1)
          and np.isnan(s[:, 2]).all() and np.isnan(s[:, 3]).all())
    print("selftest", "PASS" if ok else f"FAIL n={n} s={s} ref={ref0},{ref1}")
    return ok


# ── Modus --dump: EIN Run, in der Venv seiner Pipeline ─────────────────────────
def _dump(tag, run, out):
    root = REPOS[tag][0]
    os.chdir(root)
    if tag == "T":
        sys.path.insert(0, str(root))
        from simple_functions import apply_models, load_models, load_parameters, load_samples
        parameters = load_parameters(f"Parameters.{run}")
        samples    = load_samples(f"Runs/{run}/results")
    else:
        sys.path.insert(0, str(root))
        from vfield.config import load_run_parameters as load_parameters
        from vfield.field_model import apply_models, load_models
        from vfield.inference import load_samples
        parameters = load_parameters(f"Runs/{run}")
        samples    = load_samples(f"Runs/{run}")
    v_mean, _ = apply_models(load_models(parameters), samples)
    geo = parameters["geometry"]
    v_mean = np.asarray(v_mean, dtype=float)
    shape = tuple(int(s) for s in geo["shape"])
    if v_mean.shape != (3, *shape):
        sys.exit(f"[{tag}] {run}: Feld {v_mean.shape} passt nicht zu geometry.shape {shape}")
    np.savez_compressed(out, mean=v_mean,
                        origin=np.asarray(geo["origin"], float),
                        shape=np.asarray(shape, int),
                        distances=np.asarray(geo["distances"], float))
    print(f"[{tag}] {run}: {shape} → {out.name}")


def _checkpoint(tag, run):
    root = REPOS[tag][0]
    return root / "Runs" / run / ("results/last.pkl" if tag == "T" else "last.pkl")


def _load_run(tag, run, refresh):
    """Mittelwertfeld eines Runs aus dem Cache (bei Bedarf per Subprozess erzeugen)."""
    ckpt = _checkpoint(tag, run)
    if not ckpt.exists():
        raise FileNotFoundError(f"kein Checkpoint {ckpt}")
    cache = CACHE_DIR / f"{tag}_{run}.npz"
    if refresh or not cache.exists() or cache.stat().st_mtime < ckpt.stat().st_mtime:
        py = REPOS[tag][1]
        if not py.exists():
            raise FileNotFoundError(f"Venv fehlt: {py}")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([str(py), str(Path(__file__).resolve()), "--dump", tag, run, str(cache)])
        if r.returncode or not cache.exists():
            raise RuntimeError("Laden in der Pipeline-Venv fehlgeschlagen (Ausgabe oben)")
    z = np.load(cache)
    return {k: z[k] for k in ("mean", "origin", "shape", "distances")}


def _axes(g):
    return [g["origin"][i] + np.arange(int(g["shape"][i])) * g["distances"][i] for i in range(3)]


def main():
    from scipy.interpolate import RegularGridInterpolator
    refresh = "--refresh" in sys.argv[1:]
    runs = [("C", r) for r in CLAUDE_RUNS] + [("T", r) for r in TAURUS_RUNS]
    if TARGET not in runs:
        runs.insert(0, TARGET)

    fields, failed = {}, []
    for tag, run in runs:
        print(f"── [{tag}] {run}", flush=True)
        try:
            fields[(tag, run)] = _load_run(tag, run, refresh)
        except Exception as e:
            print(f"   ÜBERSPRUNGEN: {e}")
            failed.append(f"{tag}:{run}")
    if TARGET not in fields:
        sys.exit(f"Ziel-Run {TARGET} nicht ladbar — Abbruch.")

    tgt = fields[TARGET]
    t_axes = _axes(tgt)
    pts = np.stack(np.meshgrid(*t_axes, indexing="ij"), axis=-1).reshape(-1, 3)
    for (tag, run), f in fields.items():
        ratio = np.max(np.maximum(f["distances"] / tgt["distances"],
                                  tgt["distances"] / f["distances"]))
        if ratio > MAX_SPACING_RATIO:
            sys.exit(f"[{tag}] {run}: Schrittweite {f['distances']} vs. Ziel {tgt['distances']} "
                     f"(Faktor {ratio:.2f}) — vorher auf das gröbste Gitter glätten. Abbruch, "
                     f"bitte entscheiden, wie geglättet werden soll.")

    used, means = [], {}
    for (tag, run), f in fields.items():
        if (tag, run) == TARGET:
            m = f["mean"].reshape(3, -1)          # Zielgitter: exakt, ohne Interpolation
        else:
            ax = _axes(f)
            m = np.stack([RegularGridInterpolator(ax, f["mean"][c], method="linear",
                                                  bounds_error=False, fill_value=np.nan)(pts)
                          for c in range(3)])
        cov = np.isfinite(m[0]).mean()
        if cov == 0:
            print(f"[{tag}] {run}: kein Überlapp mit dem Zielgitter — ignoriert.")
            continue
        print(f"[{tag}] {run}: Gitter {tuple(f['shape'].tolist())} @ {tuple(f['origin'].tolist())}, "
              f"deckt {cov:.0%} des Zielgitters")
        used.append(f"{tag}:{run}")
        means[(tag, run)] = m

    shape = tuple(int(s) for s in tgt["shape"])
    print(f"\n{len(used)} Runs, Zielgitter [{TARGET[0]}] {TARGET[1]} {shape}")
    out, groups = {}, []
    for g, tags in GROUPS.items():
        sel = [m for (tag, _), m in means.items() if tag in tags]
        if len(sel) < 2:
            print(f"{g:4s}: {len(sel)} Run(s) — Variante entfällt")
            continue
        n_runs, sig = spread(np.stack(sel))
        out[f"spread_{g}"] = sig.reshape(3, *shape)
        out[f"n_runs_{g}"] = n_runs.reshape(shape)
        groups.append(g)
        mag = np.sqrt((sig ** 2).sum(axis=0))
        print(f"{g:4s}: {len(sel):2d} Runs, |σ| {np.nanmin(mag):.3f} … {np.nanmax(mag):.3f} km/s "
              f"(Median {np.nanmedian(mag):.3f}), n_runs {n_runs.min()}…{n_runs.max()}")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(OUTPUT, **out, groups=np.array(groups),
                        origin=tgt["origin"], shape=np.asarray(shape), distances=tgt["distances"],
                        runs=np.array(used), target=np.array(f"{TARGET[0]}:{TARGET[1]}"))
    if failed:
        print(f"ÜBERSPRUNGEN: {', '.join(failed)}")
    print(f"→ {OUTPUT}")


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(0 if _selftest() else 1)
    if len(sys.argv) >= 5 and sys.argv[1] == "--dump":
        _dump(sys.argv[2], sys.argv[3], Path(sys.argv[4]))
    else:
        main()
