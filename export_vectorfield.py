"""
export_vectorfield.py  (Viewer/ — gemeinsamer Export für BEIDE Repos)
─────────────────────
Berechnet alle Feldgrößen direkt aus den NIFTy-Ergebnissen und bettet sie in
die HTML-Vorlage (Viewer/vectorfield_viewer.html) ein.

    Was exportiert wird, steht in der Liste DATASETS unten (ein Eintrag pro
    Region; run=None = nur Sterne, kein Feld). Alle Einträge landen in EINER
    Datei; der Viewer wechselt oben in der Sidebar zwischen ihnen.

      ../ClaudeVelocityField/.venv/bin/python export_vectorfield.py          (DATASETS)
      ../ClaudeVelocityField/.venv/bin/python export_vectorfield.py claude <run>
      ../TaurusVelocityField/.venv/bin/python export_vectorfield.py taurus [<run>]
    Optionen: --dataset=<name> (nur diese DATASETS-Einträge, mehrfach),
              --name=<datei> (Ausgabename), --dust (zusätzlich _dust.html)

    taurus → TaurusVelocityField (Thesis-Runs, alte Pipeline):
             Runs/<name>/results/last.pkl + Parameters/<name>.py,
             simple_functions.py im Repo-Root, eta-Rekonstruktion aus den
             Posterior-Latents.  Venv: TaurusVelocityField/.venv
    claude → ClaudeVelocityField (neue vfield-Pipeline):
             Runs/<name>/last.pkl + parameters_used.txt (kann nie vom
             Checkpoint abdriften), Loader aus dem vfield-Paket,
             fit_used/rv_used/eta aus dem ECHTEN Inferenz-Code (vfield), also
             auch nach outside_sample_policy. Runs ohne Noise Estimation
             haben kein eta; der Viewer blendet die Felder dann aus.
             Venv: ClaudeVelocityField/.venv

Erzeugt: Viewer/Runs/<name>.html — kompakt (ohne Dustmap, Local Bubble nur
in den groben Stufen); mit --dust zusätzlich Viewer/Runs/<name>_dust.html
(mit Dustmap und voller Local Bubble). <name>: continued_work (DATASETS),
der Run (`<repo> <run>`), die --dataset-Namen (z. B. taurus_dr4) oder --name.
Datenformat 2: {"format":2, "datasets":[{name, meta, stars, voxels?}],
"reference_objects"} — Sterne als Spalten, Voxel 16-Bit-quantisiert (_q16).
Viewer/Runs/thesis/ hält die eingefrorenen BSc-Thesis-Aufnahmen: dorthin
schreibt der Export nie (_guard_output).
"""

# ── Repo-Wahl ─────────────────────────────────────────────────────────────────
REPO = "claude"          # "taurus" | "claude"  (CLI-Argument 1 überschreibt)

import base64
import json
import math
import os
import sys
from pathlib import Path

# ── Batch-Export ──────────────────────────────────────────────────────────────
# `python export_vectorfield.py batch` exportiert für JEDEN Eintrag die
# kompakte Version nach Viewer/Runs/<run>.html — Venv je Pipeline wird
# automatisch gewählt (Subprozess). Key "T" = TaurusVelocityField,
# "C" = ClaudeVelocityField. index.html-Einträge bleiben Handarbeit.
# Die Thesis-Aufnahmen dieser Runs liegen eingefroren in Viewer/Runs/thesis/
# (<run>_light.html); ein Batch-Lauf legt daneben NEUE Dateien in Runs/ an.
BATCH_RUNS = {
    "T": ["parameters_old", "ruwe_test", "test_new_param"],
    "C": ["test_no_sigma_seed", "test_no_sigma_seed2", "test_with_sigma"],
}

if len(sys.argv) > 1 and sys.argv[1].strip().lower() == "batch":
    import subprocess
    _VIEWER = Path(__file__).resolve().parent
    _WS     = _VIEWER.parent
    _CFG = {"T": ("taurus", _WS / "TaurusVelocityField/.venv/bin/python"),
            "C": ("claude", _WS / "ClaudeVelocityField/.venv/bin/python")}
    fails, done = [], []
    for tag, runs in BATCH_RUNS.items():
        key = str(tag).strip().upper()[:1]
        if key not in _CFG:
            sys.exit(f"BATCH_RUNS-Key {tag!r}: muss mit 'T' oder 'C' beginnen.")
        repo_long, venv_py = _CFG[key]
        if not venv_py.exists():
            sys.exit(f"Venv fehlt: {venv_py}")
        for run in runs:
            print(f"\n═══ [{key}] {run} ═══", flush=True)
            r = subprocess.run([str(venv_py), str(Path(__file__).resolve()),
                                repo_long, run])
            (fails if r.returncode else done).append(f"[{key}] {run}")
    print(f"\nBatch fertig: {len(done)} ok" + (f", FEHLGESCHLAGEN: {fails}" if fails else ""))
    for name in done:
        run = name.split("] ", 1)[1]
        p = _VIEWER / "Runs" / f"{run}.html"
        if p.exists():
            print(f"  {p.name}  ({p.stat().st_size/1e6:.1f} MB)")
    sys.exit(1 if fails else 0)

import numpy as np
import pandas as pd
from scipy.special import erf
from scipy.interpolate import RegularGridInterpolator
from astropy.coordinates import Galactic, ICRS
import astropy.units as u_ap

# Flags von den Positionsargumenten trennen
# --dataset=<name> (mehrfach möglich): nur diese DATASETS-Einträge exportieren
# --name=<datei>: Ausgabename (Runs/<datei>.html), sonst s. OUTPUT_NAME unten
# --dust: zusätzlich Runs/<name>_dust.html mit Dustmap + voller Local Bubble
ONLY_DATASETS = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--dataset=")]
_name_flags   = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--name=")]
SAVE_HTML_DUST = "--dust" in sys.argv[1:]
_known_flags = ("--dataset=", "--name=", "--dust")
_bad_flags = [a for a in sys.argv[1:] if a.startswith("--") and not a.startswith(_known_flags)]
if _bad_flags:
    sys.exit(f"Unbekannte Option(en): {_bad_flags} — bekannt: --dataset=…, --name=…, --dust")
_args = [a for a in sys.argv[1:] if not a.startswith("--")]
if _args:
    REPO = _args[0]
REPO = str(REPO).strip().lower()   # case-insensitiv: "Taurus"/"CLAUDE"/… ok
if REPO not in ("taurus", "claude"):
    sys.exit(f"REPO muss 'taurus' oder 'claude' sein, nicht {REPO!r}")

VIEWER_DIR  = Path(__file__).resolve().parent
WORKSPACE   = VIEWER_DIR.parent
TAURUS_ROOT = WORKSPACE / "TaurusVelocityField"
CLAUDE_ROOT = WORKSPACE / "ClaudeVelocityField"
REPO_ROOT   = TAURUS_ROOT if REPO == "taurus" else CLAUDE_ROOT
REPO_TAG    = "T" if REPO == "taurus" else "C"
print(f"Repo: {REPO} [{REPO_TAG}] — {REPO_ROOT}")

# Beide Modi arbeiten mit Repo-relativen Pfaden (Runs/, Data/, Parameters.*)
os.chdir(REPO_ROOT)
if REPO == "taurus":
    sys.path.insert(0, str(REPO_ROOT))
    from simple_functions import (
        apply_models, calculate_mask, load_models, load_parameters, load_samples,
        gal_to_icrs,
    )
else:
    # die früheren Visualisation/simple_functions liegen jetzt im vfield-Paket
    sys.path.insert(0, str(REPO_ROOT))
    from vfield.config import load_run_parameters as load_parameters
    from vfield.coordinates import calculate_mask, gal_to_icrs
    from vfield.field_model import apply_models, load_models
    from vfield.inference import load_samples
    from vfield.data_loading import load_stellar_data
    from vfield.likelihood import SAMPLED_POPULATIONS, _prepare_sampled_population

# ── Ausgabe-Konfiguration ──────────────────────────────────────────────────────
HTML_TEMPLATE          = VIEWER_DIR / "vectorfield_viewer.html"
OUTPUT_DIR             = VIEWER_DIR / "Runs"
FROZEN_DIR             = OUTPUT_DIR / "thesis"   # eingefrorene Thesis-Aufnahmen
DEFAULT_OUTPUT_NAME    = "continued_work"        # Export der DATASETS-Liste
SAVE_JSON              = False
JSON_OUTPUT            = VIEWER_DIR / "saves/vectorfield_data.json"
# Kompakte Version (immer): ohne Dustmap und nur mit den N gröbsten
# Local-Bubble-Stufen. Die _dust-Version (--dust) hat beides voll.
COMPACT_LB_LEVELS      = 2

# Inter-Run-Streuung aus run_spread.py (eigenes Skript, s. dort). Wird an jeden
# Datensatz gehängt, dessen Gitter GENAU das Zielgitter der Datei ist; fehlt die
# Datei oder passt kein Gitter, exportiert der Viewer einfach ohne "Run spread".
RUN_SPREAD_FILE        = VIEWER_DIR / "saves/values/run_spread.npz"

# ── Datensätze (ein Eintrag pro Region; Reihenfolge = Wechsler im Viewer) ──────
#   name        Anzeigename im Viewer-Wechsler. Eindeutig — der Viewer speichert
#               seine Einstellungen unter diesem Namen.
#   run         Run-Ordner (claude: Runs/<run>, taurus: Runs/<run>/results).
#               None = nur Sterne: kein Feld, keine Maske/Achsen/Residuen.
#   stars       Stern-CSV (repo-relativ). Mit run optional: claude nimmt dann
#               die Datei aus der Run-Config (data.filename). Fremde Kataloge
#               dürfen Spalten auslassen (fehlende Werte bleiben leer); Pflicht
#               sind nur source_id und X/Y/Z.
#   masses      Chronos-Massen-CSV (optional, per source_id zugeordnet). Ganz
#               ohne Massen maskiert der Viewer über die Sterndichte.
#   mask_level  Default-Maskenschwelle (optional, nur mit run): M☉/pc³ mit
#               Massen, sonst Sterne/pc³.
#   default     False = nur mit --dataset exportiert, nicht im Standard-
#               Export (continued_work). Fehlt = True.
#   gaia_release "DR3" | "DR4" — steht im Viewer in der Run Information (I).
#               Optional: ohne Eintrag kommt es aus der Run-Config
#               (data.gaia_release; taurus-Repo immer DR3) bzw. bei reinen
#               Sternkatalogen aus der Spalte dr4_match (DR4-Kopie). Ein
#               Eintrag, der dem widerspricht, bricht den Export ab.
DATASETS_BY_REPO = {
    "claude": [
        dict(name="Taurus", run="test_no_sigma",
             masses="../Chronos/Masses/results.csv",
             # Wert wie plot_data.py (die neuen Configs haben keine
             # posterior_plotting-Sektion mehr)
             mask_level=0.001, gaia_release="DR3"),
        # Katalog + Gaia-DR3-Spalten: vfield/tools/gaia_enrich.py im ClaudeVelocityField.
        # stars explizit: data.filename der Run-Config hat keine Gaia-Spalten.
        # Ohne Massen, Maske also über die Sterndichte.
        dict(name="Perseus", run="perseus",
             stars="Data/perseus_r26_anker_catalog_gaia.csv", gaia_release="DR3"),
        # Gaia-DR4-Kopie der Taurus-Liste (gaia_enrich.py --dr4), nur Sterne —
        # Vorschau ohne Feld, bis ein DR4-Run existiert:
        #   python export_vectorfield.py claude --dataset="Taurus DR4"
        dict(name="Taurus DR4", run=None, default=False,
             stars="Data/DR4/taurus_core_sigma_age-Feb-2025-luhman-comparison.csv",
             masses="../Chronos/Masses/results.csv", gaia_release="DR4"),
    ],
    "taurus": [
        dict(name="Taurus", run="final_run",
             stars="Data/taurus_core_sigma_age-Feb-2025-luhman-comparison.csv",
             masses="Data/Chronos.csv"),
    ],
}
DATASETS = DATASETS_BY_REPO[REPO]
if ONLY_DATASETS:
    _unknown = [n for n in ONLY_DATASETS if n not in {d["name"] for d in DATASETS}]
    if _unknown:
        sys.exit(f"--dataset: {_unknown} nicht in DATASETS "
                 f"({', '.join(d['name'] for d in DATASETS)})")
    DATASETS = [d for d in DATASETS if d["name"] in ONLY_DATASETS]
else:
    DATASETS = [d for d in DATASETS if d.get("default", True)]
if len(_args) > 1:   # CLI `<repo> <run>`: genau dieser eine Run
    DATASETS = [dict(DATASETS[0], run=_args[1])]

# Ausgabename: --name, sonst der Run (`<repo> <run>`), sonst die --dataset-
# Namen (z. B. "Taurus DR4" → taurus_dr4), sonst continued_work.
def _slug(text):
    return "".join(ch if ch.isalnum() else "_" for ch in str(text).lower()).strip("_")

if _name_flags:
    OUTPUT_NAME = _slug(_name_flags[-1])
elif len(_args) > 1:
    OUTPUT_NAME = _slug(_args[1])
elif ONLY_DATASETS:
    OUTPUT_NAME = "_".join(_slug(n) for n in ONLY_DATASETS)
else:
    OUTPUT_NAME = DEFAULT_OUTPUT_NAME
HTML_OUTPUT      = OUTPUT_DIR / f"{OUTPUT_NAME}.html"
HTML_OUTPUT_DUST = OUTPUT_DIR / f"{OUTPUT_NAME}_dust.html"


def _guard_output(path):
    """Viewer/Runs/thesis/ ist das Archiv der BSc-Thesis-Aufnahmen
    (Thesis-Hauptversion test_no_sigma_{full,light} + die übrigen Runs der
    Landing Page): dorthin schreibt der Export NIE."""
    if path is None:
        return
    path = Path(path).resolve()
    if FROZEN_DIR.resolve() in path.parents:
        sys.exit(f"ABBRUCH: {path} liegt im Archiv der eingefrorenen Thesis-"
                 f"Aufnahmen (Viewer/Runs/thesis/) und wird nicht geschrieben.")

_guard_output(HTML_OUTPUT)
_guard_output(HTML_OUTPUT_DUST if SAVE_HTML_DUST else None)
OUTPUT_DIR.mkdir(exist_ok=True)

# Referenz-Assets (Local-Bubble-/Dustmap-npz): eigener Ordner zuerst, dann die
# saves/values beider Repos (dort liegen die bereits berechneten Dateien).
_ASSET_DIRS = [
    VIEWER_DIR / "saves" / "values",
    TAURUS_ROOT / "saves" / "values",
    CLAUDE_ROOT / "saves" / "values",
]

def _find_asset(name):
    for d in _ASSET_DIRS:
        if (d / name).exists():
            return d / name
    return None

# Sonnenbewegung relativ zum LSR (Schönrich et al. 2010, U,V,W in km/s)
SUN_MOTION_LSR = [11.1, 12.2, 7.3]

# Bandbreiten-Faktor der KDE-Massendichte (scipy gaussian_kde bw_method-Skalar:
# Kovarianz = Datenkovarianz · smooth²). Wandert als meta.kde in den Export, damit
# der Viewer die Dichte LIVE neu rechnen kann (andere Bandbreite / nur bestimmte
# Sterngruppen) und mit diesem Wert exakt die exportierte Dichte reproduziert.
KDE_SMOOTH = 0.2


# =============================================================================
# Hilfsfunktionen
# =============================================================================

def _minmax(arr, mask):
    """Min/Max über endliche Maskenvoxel."""
    vals = arr[mask]
    vals = vals[np.isfinite(vals)]
    return (float(vals.min()), float(vals.max())) if len(vals) else (0.0, 1.0)

def _f(v):
    try:
        f = float(v)
        return None if np.isnan(f) else round(f, 4)
    except Exception:
        return None

def _sid(v):
    s = str(v).strip() if v is not None else ""
    return s if s and s.lower() != "nan" else None

def _cat(v):
    """Kategorie-String (Gruppenname) → None für 'kein Wert'.

    Das Stern-CSV kodiert 'gehört zu keiner Luhman-Gruppe' als '-'; im Viewer
    ist das ein fehlender Wert (grauer Punkt, ∅-Toggle), kein eigener Name.
    """
    s = str(v).strip() if v is not None else ""
    return s if s and s not in ("-", "nan", "NaN", "None") else None

def _icrs_to_gal_uvw(ra_deg, dec_deg, dist_pc, pmra, pmdec, rv):
    """ICRS (ra,dec,dist,pmra,pmdec,rv) -> Galactic Cartesian velocity U,V,W [km/s].
    Self-contained (statt aus simple_functions importiert — das Claude-Repo hat
    kein icrs_to_gal), identische astropy-Transformation wie
    TaurusVelocityField/simple_functions.py:icrs_to_gal. Mit rv=0 liefert das
    die reine PM-Geschwindigkeit (tangential, ohne Radialanteil) — s.
    plot_data.py U_star_pm_only."""
    coords = ICRS(
        ra=ra_deg * u_ap.deg, dec=dec_deg * u_ap.deg, distance=dist_pc * u_ap.pc,
        pm_ra_cosdec=pmra * (u_ap.mas/u_ap.yr), pm_dec=pmdec * (u_ap.mas/u_ap.yr),
        radial_velocity=rv * (u_ap.km/u_ap.s),
    )
    gal = coords.transform_to(Galactic())
    gal.representation_type = "cartesian"
    gal.differential_type = "cartesian"
    return (gal.U.to(u_ap.km/u_ap.s).value,
            gal.V.to(u_ap.km/u_ap.s).value,
            gal.W.to(u_ap.km/u_ap.s).value)

def _num(x):
    """Voxel value → float, aber NaN/Inf → None. Sonst schriebe json.dumps ein
    NaN-Literal (ungültiges JSON für die SAVE_JSON-Datei; im HTML-Embed liest
    der Viewer die Felder mit `?? 0`, null wird also sauber zu 0)."""
    x = float(x)
    return x if math.isfinite(x) else None

def _col(arr, decimals):
    """Voxel-Spalte → gerundete Python-Liste, NaN/Inf → None (wie `_num`)."""
    a = np.round(np.asarray(arr, dtype=float).ravel(), decimals)
    return [float(v) if math.isfinite(v) else None for v in a]

def _col_sig(arr, digits, floor=0.0):
    """Wie `_col`, aber auf `digits` SIGNIFIKANTE Stellen statt Nachkommastellen.

    Für die Dichten: sie überstreichen viele Größenordnungen (mass_density
    reicht von ~1e-8 bis 2e-2). Feste Nachkommastellen würden die kleinen Werte
    auf ein Raster zwingen, das grob genug ist, um Vergleiche am unteren Ende
    des Masken-Sliders kippen zu lassen — mit 6 Nachkommastellen wanderten bei
    Level 1e-5 fünfzig Voxel in bzw. aus der Maske. Relative Rundung hält die
    Maske auf allen Slider-Stufen exakt und kostet dasselbe an Bytes.

    `floor` schneidet den unteren KDE-Schwanz ab (Werte wie 2e-63, die als
    volle Mantisse im JSON stehen würden). Mit 1e-9 liegt der Schnitt vier
    Dekaden unter der kleinsten erreichbaren Maskenstufe.
    """
    out = []
    for v in np.asarray(arr, dtype=float).ravel():
        if not math.isfinite(v):
            out.append(None)
        elif v == 0.0 or abs(v) < floor:
            out.append(0.0)
        else:
            out.append(round(float(v), -int(math.floor(math.log10(abs(v)))) + digits - 1))
    return out

def _minisanity_tail(result_name):
    """Letzter Iterationsblock aus minisanity.txt (Konvergenz-Diagnose)."""
    path = (REPO_ROOT / "Runs" / result_name /
            ("minisanity.txt" if REPO == "claude" else "results/minisanity.txt"))
    if not path.exists():
        return f"minisanity.txt not found ({path.name})"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    # Die Datei wächst pro Iteration; interessant ist die letzte. Jeder Block
    # beginnt mit der Zeile über die Sampling-Schritte.
    starts = [i for i, l in enumerate(lines)
              if l.startswith("OPTIMIZE_KL: #(Nonlinear sampling steps)")]
    block = lines[starts[-1]:] if starts else lines[-40:]
    return "\n".join(block).rstrip()


def _parameters_dump(result_name, parameters):
    """Der Konfigurations-Dump des Runs als Text + Herkunftsvermerk.

    claude schreibt `parameters_used.txt` neben den Checkpoint — die kann per
    Konstruktion nicht vom Run abgedriftet sein. taurus kennt das nicht; dort
    wird das Parameter-Modul geladen und im selben pprint-Format ausgegeben.
    Existiert es nicht mehr, sagt der Viewer das ehrlich, statt etwas zu zeigen,
    das vielleicht gar nicht der Run war.
    """
    if REPO == "claude":
        path = REPO_ROOT / "Runs" / result_name / "parameters_used.txt"
        if path.exists():
            return path.read_text(encoding="utf-8", errors="replace").rstrip(), \
                   "parameters_used.txt, written by the run itself"
        return "", "No parameters_used.txt next to the checkpoint."
    py = REPO_ROOT / "Parameters" / f"{result_name}.py"
    if py.exists() and parameters is not None:
        import pprint
        return pprint.pformat(parameters, width=100).rstrip(), \
               f"rebuilt from Parameters/{result_name}.py (this pipeline does not " \
               "write a parameter dump; the file may have been edited since the run)"
    return "", ("The exact parameters of this run are no longer available — "
                f"Parameters/{result_name}.py does not exist any more.")


def _kde_eval_spacing(shape, distances):
    """Schrittweite des Gitters, auf dem `calculate_mask` die KDE auswertet.

    Seit Juli 2026 werten BEIDE Repos auf den Feldknoten aus (origin + k*d) —
    der alte np.mgrid-Weg mit inklusiven Enden im Taurus-Repo ist korrigiert.
    Der Wert wandert trotzdem in den Export: der Viewer soll das Gitter lesen
    statt eine Konvention zu raten, und bereits gebackene HTML-Dateien ohne
    diesen Key fallen dort auf die alte Formel zurück, die für sie richtig ist.
    """
    return [float(d) for d in distances]

def _gal_lbd_to_xyz(l, b, d_pc):
    lr, br = np.radians(l), np.radians(b)
    return [float(d_pc*np.cos(br)*np.cos(lr)),
            float(d_pc*np.cos(br)*np.sin(lr)),
            float(d_pc*np.sin(br))]

def _region_kinematics(l, b, d_pc, pm_l_cosb, pm_b, vr):
    c = Galactic(l=l*u_ap.deg, b=b*u_ap.deg, distance=d_pc*u_ap.pc,
                 pm_l_cosb=pm_l_cosb*u_ap.mas/u_ap.yr,
                 pm_b=pm_b*u_ap.mas/u_ap.yr,
                 radial_velocity=vr*u_ap.km/u_ap.s)
    cart = c.cartesian; vel = cart.differentials['s']
    pos = [float(cart.x.to(u_ap.pc).value),
           float(cart.y.to(u_ap.pc).value),
           float(cart.z.to(u_ap.pc).value)]
    uvw = [float(vel.d_x.to(u_ap.km/u_ap.s).value),
           float(vel.d_y.to(u_ap.km/u_ap.s).value),
           float(vel.d_z.to(u_ap.km/u_ap.s).value)]
    return [round(p,2) for p in pos], [round(v,2) for v in uvw]


# =============================================================================
# Modell-Power-Spektren (Amplituden-Modell des Forward-Modells, pro Sample)
# =============================================================================
# Beide Pipelines modellieren jede Geschwindigkeitskomponente als nifty-
# CorrelatedField; das inferierte AMPLITUDEN-Spektrum a_c(k) ist Teil des
# Forward-Modells (Latents {c}_fluctuations/_loglogavgslope/_spectrum) und pro
# Posterior-Sample auswertbar — genau die glatten Kurven aus Hutschenreuter+
# 2026 Fig. 4 (dünne Sample-Linien + Mittel), statt der verrauschten FFT-
# Schalenmittel des Posterior-Means.
#
# Normierung: numerisch verifiziert gilt E|FFT_k|² = a(k)²/dV² (FFT =
# unnormierte DFT, dV = Voxelvolumen; auf 3 Gittern geprüft, unabhängig von
# Shape/Padding). Der Viewer zeichnet als FFT-Schätzer E_c(k) =
# ½·mean_shell|FFT|², also exportieren wir P_c(k) = ½·a_c(k)²/dV² — beide
# Kurven liegen damit auf DERSELBEN y-Skala. (Der FFT-Schätzer bleibt trotzdem
# systematisch darunter: er sieht nur die maskierten Voxel, zero-gepaddet.)
#
# Slope: nifty non_parametric_kind="amplitude" (Default beider Pipelines) →
# der loglogavgslope-Latent parametrisiert das AMPLITUDEN-Spektrum, die
# Power-Spektrum-Steigung ist das DOPPELTE. Exportiert wird die Power-Konvention
# (passt zur gezeichneten Kurve a², wie "p.s. slope" in Hutschenreuter Tab. 1).

def _model_spectra(parameters, samples):
    """→ meta.model_spectra-Dict oder None (Fehler werden geloggt, nie fatal)."""
    try:
        import jax
        import nifty.re as jft

        tree = samples.samples.tree
        fmk  = parameters["model"]["field_model_kwargs"]
        corr = fmk["correlation_params"]["main"]
        distances = tuple(float(d) for d in parameters["geometry"]["distances"])
        dV = float(np.prod(distances))

        # Latent-Präfixe aus dem Posterior (robust gegen gedriftete Parameter-
        # files): "x_loglogavgslope" (claude), "x_main_…" (taurus),
        # "main_…" (single_power_spectrum, beide Repos).
        prefixes = sorted(k[: -len("_loglogavgslope")] for k in tree
                          if k.endswith("_loglogavgslope"))
        comp_of = {"x": "vx", "y": "vy", "z": "vz", "m": "all"}
        if not prefixes or any(p[0] not in comp_of for p in prefixes):
            print(f"model spectra: unerwartete Latent-Präfixe {prefixes} — übersprungen.")
            return None

        n_total = None
        k_out, components = None, {}
        for p in prefixes:
            comp = comp_of[p[0]]
            # Gitter des CorrelatedField = Shape des xi-Latents (Checkpoint ist
            # ground truth — zero_pad_pixels im Parameterfile driftet gern).
            nshape = tuple(int(s) for s in np.shape(tree[f"{p}_xi"])[-3:])
            cfm = jft.CorrelatedFieldMaker(f"{p}_")
            cfm.add_fluctuations(nshape, distances, **corr["fluctuations"])
            cfm.set_amplitude_total_offset(offset_mean=0.0, offset_std=(1.0, 0.5))
            cfm.finalize()
            amp = cfm.fluctuations[0]
            hg  = cfm._target_grids[0].harmonic_grid
            ml   = np.asarray(hg.mode_lengths)        # k [1/pc], 0 = Zeromode
            mult = np.asarray(hg.mode_multiplicity)

            A = np.asarray(jax.vmap(amp)(samples.samples))   # (n_samples, n_k)
            P = 0.5 * A**2 / dV**2                           # E_c(k)-Konvention des Viewers
            n_total = P.shape[0]

            # Log-k-Binning auf ≤64 Punkte (Multiplizitäts-gewichtet): die Zahl
            # der unikaten Modenlängen wächst mit dem Gitter in die Zehntausende,
            # die Kurve ist aber glatt — 64 log-Bins reichen fürs Zeichnen.
            sel = ml > 0
            lk, w, Pv = np.log(ml[sel]), mult[sel].astype(float), P[:, sel]
            nb = min(64, len(lk))
            edges = np.linspace(lk.min(), lk.max() + 1e-12, nb + 1)
            idx = np.clip(np.digitize(lk, edges) - 1, 0, nb - 1)
            wsum = np.bincount(idx, weights=w, minlength=nb)
            keep = wsum > 0
            kb = np.exp(np.bincount(idx, weights=w * lk, minlength=nb)[keep] / wsum[keep])
            Pb = np.vstack([np.bincount(idx, weights=w * row, minlength=nb)[keep] / wsum[keep]
                            for row in Pv])                   # (n_samples, n_bins)

            if k_out is None:
                k_out = kb
            elif len(kb) != len(k_out) or not np.allclose(kb, k_out):
                print("model spectra: Komponenten auf verschiedenen k-Gittern — übersprungen.")
                return None

            # ALLE Sample-Linien (User-Entscheid Aug 2026). Der frühere ≤30-
            # Deckel sparte bei einem 40-Sample-Run 15 KB von 12 MB und kostete
            # dafür die vollständige Streuung im Bild — kein guter Tausch. Läuft
            # doch einmal ein Run mit sehr vielen Samples auf (die Linien
            # verschmieren dann optisch zur Fläche), ist HIER die Stelle für eine
            # neue Schranke; der Viewer kommt mit beidem klar und schreibt die
            # gezeichnete Zahl dann wieder neben n_samples (s. _psSampleNote).
            rows = np.arange(Pb.shape[0])
            # Slope: der Latent ist STANDARDISIERT (xi-Raum); physikalisch wird
            # er über den NormalPrior des cf-Modells: mean + std·xi. ×2 = Power-
            # Konvention (der Latent parametrisiert das Amplituden-Spektrum).
            sl_m, sl_s = (float(v) for v in corr["fluctuations"]["loglogavgslope"])
            sl = sl_m + sl_s * np.asarray(tree[f"{p}_loglogavgslope"], dtype=float).ravel()
            components[comp] = {
                "P":     [_col_sig(Pb[r], 4) for r in rows],
                "mean":  _col_sig(Pb.mean(axis=0), 4),
                "slope": [round(2.0 * float(sl.mean()), 3),
                          round(2.0 * float(sl.std()), 3)],
            }
        shared = "all" in components
        print(f"model spectra: {'1 geteiltes' if shared else str(len(components))} "
              f"Spektrum(e), {len(k_out)} k-Bins, {n_total} Samples (alle exportiert)"
              + ", slopes " + ", ".join(f"{c}={v['slope'][0]}±{v['slope'][1]}"
                                        for c, v in components.items()))
        return {
            "k": _col_sig(k_out, 5),
            "shared": shared,
            "n_samples": int(n_total),
            "components": components,
            "note": ("P_c(k) = 0.5*amp_c(k)^2/dV^2 (same scale as the viewer's "
                     "FFT shell estimate); slope = power-spectrum convention "
                     "(2x the nifty amplitude loglogavgslope latent)"),
        }
    except Exception as exc:
        print(f"model spectra: nicht rekonstruierbar — {type(exc).__name__}: {exc}")
        return None


# =============================================================================
# Noise-Estimation eta (InvGamma-Faktor pro rv-Stern)
# =============================================================================
# Die rv-Likelihood skaliert jede rv-Varianz mit eta ~ InvGamma(alpha, q):
# sigma_eff = rv_err·√eta. eta existiert nur für Sterne, die MIT rv in die
# Inferenz gingen, in deren Reihenfolge; mit n_parallax_samples zerfallen sie
# in zwei Latent-Vektoren ("_w_rv" gute / "_w_rv_sampled" gesampelte Parallaxe).
# Ground truth ist das Posterior (Key-Längen) — die Parameterfiles sind teils
# gedriftet. Die Sternmenge wird deshalb aus Gaia.csv (der Datenquelle der
# Inferenz, NICHT dem Stern-CSV) rekonstruiert und gegen die Längen verifiziert.

def _eta_parallax_bad(parameters, gaia):
    """distance_cut_filter der Inferenz: Parallaxe legt den Stern mit
    Wahrscheinlichkeit < par_min_prob_mass in sein eigenes Voxel."""
    geo = parameters["geometry"]
    shape, dists = geo["shape"], geo["distances"]
    par     = gaia["parallax"].values.astype(float)
    par_err = gaia["parallax_error"].values.astype(float)
    c = ICRS(ra=gaia["ra"].values*u_ap.deg, dec=gaia["dec"].values*u_ap.deg,
             distance=(1000.0/par)*u_ap.pc).transform_to(Galactic())
    x = np.abs(np.array(c.cartesian.x.value))
    y = np.abs(np.array(c.cartesian.y.value))
    z = np.abs(np.array(c.cartesian.z.value))
    r = np.sqrt(x**2 + y**2 + z**2)
    l2i = [((s - 1) / s) / d for s, d in zip(shape, dists)]
    t_min = np.maximum.reduce([np.floor(a*l)/l/a for a, l in zip((x, y, z), l2i)])
    t_max = np.minimum.reduce([np.ceil(a*l)/l/a  for a, l in zip((x, y, z), l2i)])
    p_min = 1.0/(t_max*r)*1000.0
    p_max = 1.0/(t_min*r)*1000.0
    par_integral = 0.5*(erf((p_max - par)/(np.sqrt(2)*par_err)) -
                        erf((p_min - par)/(np.sqrt(2)*par_err)))
    return par_integral < parameters["data"]["data_set_kwargs"]["par_min_prob_mass"]


_RUWE_Q_CACHE = VIEWER_DIR / "saves" / "values" / "ruwe_threshold_gaia.npz"


def _ruwe_query_threshold(gaia):
    """Positionsabhängige RUWE-Schwelle (gaiaunlimited, crowding=True) für die
    Zeilen von Data/Gaia.csv — so haben die frühen Runs gefiltert, bevor die
    Schwelle im Code hart verdrahtet wurde.

    ⚠️ Immer aus DIESEM Frame abfragen, nie eine fertige .npy übernehmen:
    Data/Gaia.csv steht in einer anderen Zeilenreihenfolge als das Stern-CSV
    (der Aufrufer hat schon per source_id umsortiert, wie die Inferenz selbst in
    `stellar_data.load_stellar_data`), und `saves/values/ruwe_threshold.npy` im
    Taurus-Repo gehört zum Stern-CSV — gleiche Länge, andere Zuordnung. Gibt
    None zurück, wenn gaiaunlimited fehlt oder die Abfrage nicht geht (Export
    läuft dann ohne diesen Kandidaten weiter).
    """
    sid = np.asarray(gaia.index.values, dtype=str)
    if _RUWE_Q_CACHE.exists():
        d = np.load(_RUWE_Q_CACHE)
        if np.array_equal(d["source_id"], sid):
            return d["threshold"]
    try:
        from astropy.coordinates import SkyCoord
        from gaiaunlimited.selectionfunctions import binaries as gubi

        thr = np.asarray(gubi.BinarySystemsSelectionFunction().query_RUWE(
            SkyCoord(ra=np.asarray(gaia["ra"].values) * u_ap.deg,
                     dec=np.asarray(gaia["dec"].values) * u_ap.deg), crowding=True))
    except Exception as exc:
        print(f"eta: RUWE-Abfrage (gaiaunlimited) nicht möglich — {exc}")
        return None
    _RUWE_Q_CACHE.parent.mkdir(parents=True, exist_ok=True)
    np.savez(_RUWE_Q_CACHE, source_id=sid, threshold=thr)
    return thr


def _eta_from_posterior(parameters, samples, gaia, n_stars):
    """→ (eta_mean, eta_std, has_rv_mask), alles CSV-zeilengleich; NaN/None wenn
    der Run keine Noise-Estimation hat oder die Sternmenge nicht verifizierbar ist."""
    nan = np.full(n_stars, np.nan)
    tree = samples.samples.tree
    base_keys    = [k for k in tree if k.startswith("noise_estimate_") and k.endswith("_w_rv")]
    sampled_keys = [k for k in tree if k.startswith("noise_estimate_") and k.endswith("_w_rv_sampled")]
    if len(base_keys) != 1 or not parameters["model"].get("do_noise_estimation"):
        if base_keys:
            print(f"eta: {len(base_keys)} Populationen — nicht unterstützt, übersprungen.")
        return nan, nan, None

    nek   = parameters["model"]["noise_estimation_kwargs"]
    alpha = nek["alpha"]
    q     = nek["q"]
    if isinstance(q, str):
        q = alpha - 1 if q == "mean_is_one" else alpha + 1

    dsk    = parameters["data"]["data_set_kwargs"]
    rv_g   = gaia["radial_velocity"].values.astype(float)
    rve_g  = gaia["radial_velocity_error"].values.astype(float)
    ruwe_g = gaia["ruwe"].values.astype(float)

    def has_rv_mask(ruwe_thr, buggy_integral, err_max):
        rv, rve = rv_g.copy(), rve_g.copy()
        # ruwe_thr: Zahl, Array (positionsabhängige Abfrage) oder Unsinn aus einem
        # alten Parameterfile (None / der STRING "None" = keine Schwelle)
        if isinstance(ruwe_thr, str):
            try: ruwe_thr = float(ruwe_thr)
            except ValueError: ruwe_thr = None
        if dsk.get("filter_ruwe") and ruwe_thr is not None:
            bad = ruwe_g > ruwe_thr
            rv[bad] = np.nan; rve[bad] = np.nan
        f = np.isfinite(rv) & np.isfinite(rve)
        hi = dsk["rv_max"] - (rve[f] if buggy_integral else rv[f])
        integ = 0.5*(erf(hi/(np.sqrt(2)*rve[f])) -
                     erf((dsk["rv_min"] - rv[f])/(np.sqrt(2)*rve[f])))
        g = np.zeros(n_stars, bool); g[f] = integ > dsk["rv_min_prob_mass"]; f = g
        if err_max is not None:
            g = np.zeros(n_stars, bool); g[f] = rve[f] < err_max; f = g
        return f

    # Kandidaten-Strategien für die rv-Sternmenge, in Prioritätsreihenfolge:
    # 1) heutiger stellar_data.py-Stand mit den Parameterfile-Werten,
    # 2) Legacy-Stand der final_run-Ära (ruwe 1.4 hart verdrahtet, fehlerhafte
    #    rv_integral-Formel mit rv_err statt rv, noch kein filter_rv_error),
    # 3) die frühesten Runs: dieselbe fehlerhafte Formel, aber die Schwelle noch
    #    aus der positionsabhängigen gaiaunlimited-Abfrage (kostet einen Query,
    #    deshalb lazy — nur wenn 1) und 2) nicht treffen).
    cands = []
    if not dsk.get("filter_ruwe") or dsk.get("ruwe_threshold") is not None:
        cands.append(("aktuell", lambda: has_rv_mask(dsk.get("ruwe_threshold"), False, dsk.get("filter_rv_error"))))
    cands.append(("legacy-2026", lambda: has_rv_mask(1.4, True, None)))
    if dsk.get("filter_ruwe"):
        def _query_mask():
            thr = _ruwe_query_threshold(gaia)
            return None if thr is None else has_rv_mask(thr, True, None)
        cands.append(("legacy-ruwe-query", _query_mask))

    key_b = base_keys[0]
    key_s = sampled_keys[0] if sampled_keys else None
    n_b = int(np.shape(tree[key_b])[-1])
    n_s = int(np.shape(tree[key_s])[-1]) if key_s else 0
    if key_s and dsk.get("par_min_prob_mass") is None:
        print("eta: '_w_rv_sampled' ohne par_min_prob_mass — nicht rekonstruierbar.")
        return nan, nan, None
    bad_par = _eta_parallax_bad(parameters, gaia) if key_s else np.zeros(n_stars, bool)

    got = []
    for strat, make_mask in cands:
        m = make_mask()
        if m is None:
            continue
        m_b = m & ~bad_par
        m_s = m & bad_par
        got.append(f"{strat}: {int(m_b.sum())}+{int(m_s.sum())}")
        if m_b.sum() == n_b and m_s.sum() == n_s:
            break
    else:
        print(f"eta: keine Strategie trifft Posterior ({n_b}+{n_s}); Kandidaten: {got} — übersprungen.")
        return nan, nan, None

    import jax
    import nifty8.re as jft
    eta_mean = np.full(n_stars, np.nan)
    eta_std  = np.full(n_stars, np.nan)
    for key, sel in ((key_b, m_b), (key_s, m_s)):
        if key is None or not sel.any():
            continue
        es = np.asarray(jax.vmap(
            jft.InvGammaPrior(alpha, q, name=key, shape=(int(sel.sum()),))
        )(samples.samples))
        rows = np.flatnonzero(sel)
        eta_mean[rows] = es.mean(axis=0)
        eta_std[rows]  = es.std(axis=0)
    print(f"eta: Strategie '{strat}', {n_b}+{n_s} rv-Sterne, "
          f"Median {np.nanmedian(eta_mean):.2f}, Max {np.nanmax(eta_mean):.1f}")
    return eta_mean, eta_std, m


# =============================================================================
# Pro-Feld-Verarbeitung
# =============================================================================

def _q16(arr):
    """Voxel-Spalte → 16-Bit-Quantisierung als base64 (Code 65535 = kein Wert).

    Statt ~8 Byte Dezimaltext pro Wert 2 Byte binär (base64: 2.7 Byte): die
    sechs Spalten eines 26k-Gitters schrumpfen von ~1.06 MB auf ~0.42 MB. Die
    Stufe (max−min)/65534 liegt bei den Taurus-Runs unter 4e-4 km/s — feiner als
    die frühere Rundung auf 1e-3. Dekodiert im Viewer von _decodeQ16().
    """
    a = np.asarray(arr, dtype=float).ravel()
    fin = np.isfinite(a)
    lo = float(a[fin].min()) if fin.any() else 0.0
    hi = float(a[fin].max()) if fin.any() else 0.0
    step = (hi - lo) / 65534 if hi > lo else 1.0
    q = np.full(a.shape, 65535, dtype="<u2")
    q[fin] = np.round((a[fin] - lo) / step).clip(0, 65534).astype("<u2")
    return {"lo": lo, "step": step, "b64": base64.b64encode(q.tobytes()).decode("ascii")}


# Sternfelder, die der Viewer als Farbe/Plotachse anbietet (nur die mit Werten).
STAR_COLOR_FIELDS = [
    "age", "rv", "pmra", "pmdec", "mass", "mass_err", "extinction", "ruwe",
    "pmra error", "pmdec error", "rv error", "parallax error", "ra", "dec",
    "pmra residual", "pmdec residual", "rv residual",
    "pmra residual weighted", "pmdec residual weighted",
    "rv residual weighted", "rv residual eta weighted",
    "eta", "eta std", "log10 eta",
    "U", "V", "W", "BP-RP", "G-RP", "abs_g_mag",
    "v_a_lsr", "v_d_lsr",
]

# Kategorische Sternfelder: Viewer-Feld → CSV-Spalte. Optional — fehlt die Spalte,
# blendet der Viewer die Farb-/Filteroption aus.
#   name_luhman/name_sigma  Luhman-Census und SigMA-Clustering ('-' = keine Gruppe)
#   name_cluster  Perseus-Katalog (final_label)
STAR_CAT_COLUMNS = {
    "name_luhman": "name_luhman", "name_sigma": "name_sigma",
    "name_cluster": "final_label",
}

# Default-Maskenschwelle ohne Massen, als Anteil am Peak der Sterndichte: bei
# test_no_sigma liegt die Massen-Schwelle 0.001 M☉/pc³ bei 4.4 % des Peaks.
MASK_PEAK_FRAC_NO_MASS = 0.044


def _fit_star_sets(parameters, sd):
    """Sternmengen einer claude-Inferenz, Masken in sd-Reihenfolge.

    → (used, exact_rv, sampled_rv): used = der Stern steckt in einem Likelihood-
    Faktor; exact_rv/sampled_rv = die rv-Sterne in der Reihenfolge der Latents
    noise_estimate_exact/_sampled. Läuft über denselben Code wie build_likelihood
    (eingefrorene Draws + outside_sample_policy) — sd.rv_valid gilt VOR dem Drop.
    """
    exact, rv_valid = np.asarray(sd.exact, dtype=bool), np.asarray(sd.rv_valid, dtype=bool)
    model = parameters["model"]
    used, sampled_rv = exact.copy(), np.zeros_like(exact)
    for with_rv, tag in SAMPLED_POPULATIONS:
        m = ~exact & (rv_valid if with_rv else ~rv_valid)
        if not m.any():
            continue
        kept = _prepare_sampled_population(
            sd, parameters["geometry"], m, model["n_parallax_samples"],
            model["parallax_quadrature"], parameters["random_seed"], tag,
            model.get("outside_sample_policy", "error"),
            float(model.get("min_inside_fraction", 0.5)),
            f"sampled {'RV' if with_rv else 'no-RV'} population")
        if kept is None:
            continue
        used |= kept[0]
        if with_rv:
            sampled_rv = kept[0]
    return used, exact & rv_valid, sampled_rv


def _eta_from_fit(parameters, samples, sd, exact_rv, sampled_rv):
    """η pro Stern aus den noise_estimate-Latents → (mean, std) in sd-Reihenfolge.

    NaN ohne η (kein rv im Fit). Wie plot_data.py Sektion 3b; die Sternzahlen
    werden gegen die Latent-Längen geprüft, ein Mismatch lässt die Felder leer.
    """
    n = len(sd.source_id)
    eta_mean, eta_std = np.full(n, np.nan), np.full(n, np.nan)
    if not parameters["model"].get("do_noise_estimation"):
        print("eta: Run ohne Noise Estimation — Felder bleiben leer.")
        return eta_mean, eta_std
    import jax
    import nifty.re as jft
    ne, tree = parameters["model"]["noise_estimation_kwargs"], samples.samples.tree
    for key, sel in (("noise_estimate_exact", exact_rv), ("noise_estimate_sampled", sampled_rv)):
        n_sel = int(sel.sum())
        n_lat = np.shape(tree[key])[-1] if key in tree else 0
        if n_sel != n_lat:
            print(f"WARNUNG eta: {key} hat {n_lat} Sterne im Posterior, nachgespielt "
                  f"{n_sel} — Felder bleiben leer, fit_used/rv_used sind unverifiziert.")
            return np.full(n, np.nan), np.full(n, np.nan)
        if n_sel:
            prior = jft.InvGammaPrior(ne["alpha"], ne["scale"], name=key, shape=(n_sel,))
            eta = np.asarray(jax.vmap(prior)(samples.samples))
            eta_mean[sel], eta_std[sel] = eta.mean(axis=0), eta.std(axis=0)
    print(f"eta: {int(exact_rv.sum())} exakt + {int(sampled_rv.sum())} gesampelt, "
          f"Median {np.nanmedian(eta_mean):.2f}, Maximum {np.nanmax(eta_mean):.2f}")
    return eta_mean, eta_std


def _run_spread_for(origin, shape, distances, mask_bool):
    """run_spread.npz → (Voxel-Spalten, meta) oder None, wenn die Datei fehlt oder
    ihr Zielgitter nicht GENAU dieses Gitter ist. Pro Variante g (all/new/old)
    die Spalten spread{sfx}_x/y/z + n_runs{sfx}, sfx = "" für all, sonst "_g"."""
    if not RUN_SPREAD_FILE.exists():
        return None
    z = np.load(RUN_SPREAD_FILE)
    same = (list(z["shape"]) == list(shape) and np.allclose(z["origin"], origin)
            and np.allclose(z["distances"], distances))
    if not same:
        print(f"Run spread: Zielgitter {tuple(z['shape'].tolist())} @ {tuple(z['origin'].tolist())} "
              f"≠ dieses Gitter — ohne Run spread.")
        return None
    if "groups" not in z.files:
        print("Run spread: altes Dateiformat — run_spread.py neu laufen lassen. Ohne Run spread.")
        return None
    runs = [str(r) for r in z["runs"]]
    cols, groups = {}, {}
    for g in (str(x) for x in z["groups"]):
        sfx = "" if g == "all" else f"_{g}"
        sig, n = z[f"spread_{g}"].reshape(3, -1).astype(float), z[f"n_runs_{g}"].ravel().astype(float)
        for c, k in enumerate("xyz"):
            cols[f"spread{sfx}_{k}"] = sig[c]
        cols[f"n_runs{sfx}"] = n
        mag = np.sqrt((sig ** 2).sum(axis=0))
        sel = mask_bool.ravel() & np.isfinite(mag)
        lo, hi = (float(mag[sel].min()), float(mag[sel].max())) if sel.any() else (0.0, 1.0)
        tags = {"all": ("C", "T"), "new": ("C",), "old": ("T",)}.get(g, ())
        groups[g] = {"n": sum(r.split(":")[0] in tags for r in runs),
                     "min": round(lo, 4), "max": round(hi, 4)}
        print(f"Run spread [{g}]: {groups[g]['n']} Runs, |σ| in der Maske {lo:.3f} … {hi:.3f} km/s")
    return cols, {"runs": runs, "target": str(z["target"]), "groups": groups}


def _gaia_release(cfg, parameters, stars):
    """'DR3'/'DR4' des Datensatzes: DATASETS-Eintrag, sonst Run-Config, sonst
    Sternkatalog (DR4-Kopien tragen dr4_match). Widersprüche brechen ab."""
    found = {}
    if parameters is not None:
        found["Run-Config"] = ("DR3" if REPO == "taurus"
                               else str(parameters["data"].get("gaia_release", "dr3")).upper())
    found["Sternkatalog"] = "DR4" if "dr4_match" in stars.columns else "DR3"
    entry = cfg.get("gaia_release")
    if entry is not None:
        entry = str(entry).upper()
        if entry not in ("DR3", "DR4"):
            sys.exit(f"{cfg['name']}: gaia_release {cfg['gaia_release']!r} — 'DR3' oder 'DR4'.")
        found = {"Eintrag": entry, **found}
    if len(set(found.values())) > 1:
        sys.exit(f"{cfg['name']}: Gaia-Release widersprüchlich: "
                 + ", ".join(f"{k} {v}" for k, v in found.items()))
    return next(iter(found.values()))


def process_dataset(cfg):
    """
    Ein DATASETS-Eintrag → {name, meta, stars[, voxels]}. Sterne als Spalten
    (ein Array pro Größe, leere Spalten entfallen), Voxel als _q16-Spalten.
    Ohne run nur der Sternkatalog — kein Feld, keine Maske, keine Residuen.
    """
    name, run = cfg["name"], cfg.get("run")
    print(f"\n── Datensatz: {name} ({run or 'nur Sterne'}) ──")

    parameters = samples = None
    if run is not None:
        if REPO == "taurus":
            parameters = load_parameters(f"Parameters.{run}")
            samples    = load_samples(f"Runs/{run}/results")
        else:
            # neue Pipeline: parameters_used.txt im Run-Ordner ist die Wahrheit
            parameters = load_parameters(f"Runs/{run}")
            samples    = load_samples(f"Runs/{run}")
    star_csv = cfg.get("stars")
    if star_csv is None:
        if parameters is None or REPO != "claude":
            sys.exit(f"{name}: 'stars' fehlt — Stern-CSV im DATASETS-Eintrag angeben.")
        # data.path des Runs ("./Data/" bzw. "./Data/DR4/")
        star_csv = str(Path(parameters["data"]["path"]) / parameters["data"]["filename"])
    print(f"Sterne: {star_csv}")

    # ── Sternkatalog ─────────────────────────────────────────────────────────
    Taurus_core = pd.read_csv(star_csv, dtype={"source_id": str})
    n_st = len(Taurus_core)
    gaia_release = _gaia_release(cfg, parameters, Taurus_core)
    print(f"Gaia: {gaia_release}")
    for c in ("source_id", "X", "Y", "Z"):
        if c not in Taurus_core.columns:
            sys.exit(f"{name}: Pflichtspalte {c!r} fehlt in {star_csv}.")

    def col(c):
        """Optionale numerische Spalte; fehlt sie (anderer Katalog), NaN."""
        if c in Taurus_core.columns:
            return pd.to_numeric(Taurus_core[c], errors="coerce").values.astype(float)
        return np.full(n_st, np.nan)

    _star_ids = Taurus_core["source_id"].astype(np.int64).values
    # Chronos-Massen per source_id alignen (Zeilenreihenfolge nicht garantiert)
    masses_csv = cfg.get("masses")
    if masses_csv and Path(masses_csv).resolve().exists():
        Chronos = (pd.read_csv(Path(masses_csv).resolve())
                   .set_index("source_id").reindex(_star_ids))
        mcol = lambda c: (Chronos[c].values.astype(float) if c in Chronos.columns
                          else np.full(n_st, np.nan))
    else:
        if masses_csv:
            print(f"Hinweis: Massen-CSV {masses_csv} nicht gefunden — ohne Massen.")
        mcol = lambda c: np.full(n_st, np.nan)
    mass    = mcol("mass_solar")
    mass_lo = mcol("mass_lo")
    mass_hi = mcol("mass_hi")
    has_masses = bool(np.isfinite(mass).any())
    # Photometrie aus Chronos (zeilengleich alignt), sonst aus dem Stern-CSV
    def phot(c):
        m = mcol(c)
        return m if np.isfinite(m).any() else col(c)
    bp_rp, g_rp, abs_g_mag = phot("BP-RP"), phot("G-RP"), phot("abs_g_mag")

    star_x, star_y, star_z = col("X"), col("Y"), col("Z")
    pmra, pmdec, rv = col("pmra"), col("pmdec"), col("radial_velocity")
    pmra_err, pmdec_err, rv_err = col("pmra_error"), col("pmdec_error"), col("radial_velocity_error")
    ruwe = col("ruwe")
    source_id = Taurus_core["source_id"].values
    star_cats = {k: Taurus_core[c].values for k, c in STAR_CAT_COLUMNS.items()
                 if c in Taurus_core.columns}

    # Reine PM-Geschwindigkeit (rv=0) — für ALLE Sterne verfügbar, auch ohne
    # RV-Messung (anders als U/V/W). Viewer-Modus "PM only" der Sternvektoren,
    # analog plot_data.py U_star_pm_only.
    star_dist = 1000.0 / col("parallax")   # pc
    U_pm, V_pm, W_pm = _icrs_to_gal_uvw(col("ra"), col("dec"), star_dist,
                                        pmra, pmdec, np.zeros(n_st))

    num = {   # numerische Sternspalten (Viewer-Feldnamen)
        "x": star_x, "y": star_y, "z": star_z,
        "age": col("age_myr"), "ruwe": ruwe,
        "pmra": pmra, "pmdec": pmdec, "rv": rv,
        "mass": mass, "extinction": col("av"),
        # positiver Fehlerbereich der Masse als zusätzliches Plotfeld
        "mass_err": mass_hi - mass_lo,
        "BP-RP": bp_rp, "G-RP": g_rp, "abs_g_mag": abs_g_mag,
        "pmra error": pmra_err, "pmdec error": pmdec_err, "rv error": rv_err,
        "parallax error": col("parallax_error"),
        # Himmelskoordinaten [deg] (Farbe/Plotachse; x/y/z bleiben die Position)
        "ra": col("ra"), "dec": col("dec"),
        "U": col("U"), "V": col("V"), "W": col("W"),
        "U_pm": U_pm, "V_pm": V_pm, "W_pm": W_pm,
        # Perseus-Katalog: LSR-Tangentialgeschwindigkeiten
        "v_a_lsr": col("v_a_lsr"), "v_d_lsr": col("v_d_lsr"),
    }
    extra = {}   # nicht-numerische Spalten
    meta = {
        "name": name, "label": name, "repo": REPO_TAG, "result_name": run,
        "source": Path(star_csv).name,
        "gaia_release": gaia_release,   # "DR3" | "DR4", Anzeige in den Einstellungen
        "sun_motion_lsr": [round(float(c), 2) for c in SUN_MOTION_LSR],
    }
    voxels = None

    if run is not None:
        model      = load_models(parameters)
        v_mean, v_std = apply_models(model, samples)

        geo = parameters["geometry"]
        BOX_ORIGIN    = geo["origin"]
        BOX_SHAPE     = geo["shape"]
        BOX_DISTANCES = geo["distances"]

        xyz = [
            np.linspace(BOX_ORIGIN[i],
                        BOX_ORIGIN[i] + BOX_SHAPE[i] * BOX_DISTANCES[i],
                        num=BOX_SHAPE[i], endpoint=False)
            for i in range(3)
        ]
        nx, ny, nz = BOX_SHAPE

        vx, vy, vz         = v_mean
        vx_std, vy_std, vz_std = v_std
        print(f"Grid: {nx}×{ny}×{nz} = {nx*ny*nz} Voxel")

        if REPO == "taurus":
            # RUWE-Schwelle für den rv_used-Fallback (final_run-Ära hat den Key nicht
            # im Parameterfile — dort war 1.4 in stellar_data.py hart verdrahtet).
            # Alte Parameterfiles tragen hier auch mal None oder den STRING "None"
            # (= keine Schwelle) — beides darf den Export nicht abbrechen.
            RUWE_THRESHOLD = parameters["data"]["data_set_kwargs"].get("ruwe_threshold", 1.4)
            try:
                RUWE_THRESHOLD = float(RUWE_THRESHOLD)
            except (TypeError, ValueError):
                print(f"rv_used: ruwe_threshold={RUWE_THRESHOLD!r} ist keine Zahl — "
                      f"RUWE-Cut übersprungen.")
                RUWE_THRESHOLD = np.inf
            # RV-Outlier-Filter (Integral-Wahrscheinlichkeit innerhalb [rv_min, rv_max])
            rv_min       = parameters["data"]["data_set_kwargs"]["rv_min"]
            rv_max       = parameters["data"]["data_set_kwargs"]["rv_max"]
            rv_min_prob  = parameters["data"]["data_set_kwargs"]["rv_min_prob_mass"]
            rv_nan_ok    = ~np.isnan(rv) & ~np.isnan(rv_err)
            rv_integral  = 0.5 * (
                erf((rv_max - rv[rv_nan_ok]) / (np.sqrt(2) * rv_err[rv_nan_ok])) -
                erf((rv_min - rv[rv_nan_ok]) / (np.sqrt(2) * rv_err[rv_nan_ok]))
            )
            rv_in_range          = np.full(rv_nan_ok.shape, False)
            rv_in_range[rv_nan_ok] = rv_integral > rv_min_prob
            rv_corrected         = rv.astype(float).copy()
            rv_corrected[~rv_in_range] = np.nan
            # rv_used = Filterkategorien (heutiger stellar_data.py-Stand): korrektes
            # rv-Integral + filter_ruwe + filter_rv_error. Bewusst NICHT die eta-/
            # Posterior-Menge — final_run-Ära-Runs liefen mit der fehlerhaften
            # rv_integral-Formel; deren tatsächliche Sternmenge weicht ab (s. u.).
            _dsk = parameters["data"]["data_set_kwargs"]
            rv_good_mask = ~np.isnan(rv_corrected)
            if _dsk.get("filter_ruwe", True):
                rv_good_mask &= ruwe < RUWE_THRESHOLD
            if _dsk.get("filter_rv_error") is not None:
                rv_good_mask &= rv_err < _dsk["filter_rv_error"]
        else:
            # fit_used/rv_used = die ECHTEN Inferenz-Mengen: derselbe Datenlader und
            # derselbe Population-Code wie im Run (Filter + outside_sample_policy aus
            # parameters_used) — eine Nachbildung könnte vom Verwendeten abweichen.
            _data_cfg = dict(parameters["data"])
            _data_cfg["path"] = str(REPO_ROOT / "Data") + "/"
            sd = load_stellar_data(_data_cfg, parameters["geometry"])
            _fit_used, _exact_rv, _sampled_rv = _fit_star_sets(parameters, sd)
            _by_star = lambda a: pd.Series(a, index=sd.source_id).reindex(_star_ids)
            # Sterne außerhalb der Auswahl → False
            _as_mask = lambda a: _by_star(a).fillna(False).to_numpy(dtype=bool)
            extra["fit_used"] = [bool(b) for b in _as_mask(_fit_used)]
            rv_good_mask = _as_mask(_exact_rv | _sampled_rv)

        # ── Noise-Estimation eta ─────────────────────────────────────────────
        if REPO == "taurus":
            # Gaia.csv ist die Datenquelle der Inferenz (das Stern-CSV enthält
            # zusätzliche nicht-Gaia-rvs); Zeilen per source_id angleichen.
            # source_id bleibt Index (nur zum Zeilen-Alignment gebraucht; die eta-
            # Funktionen lesen nur Datenspalten). Kein reset_index → kein Spalten-
            # Insert in den sehr breiten Gaia-Frame (löst sonst pandas' Fragmentation-
            # PerformanceWarning aus).
            _gaia = pd.read_csv(os.path.join(os.path.dirname(star_csv) or ".", "Gaia.csv"),
                                dtype={"source_id": str})
            _gaia = _gaia.set_index("source_id").loc[source_id]
            eta_mean, eta_std, _eta_has_rv = _eta_from_posterior(
                parameters, samples, _gaia, n_st)
            # eta bleibt an die TATSÄCHLICHE Inferenz-Sternmenge gebunden (NaN außerhalb,
            # zeilengleich zum Stern-CSV) und überschreibt rv_used NICHT — bei Runs mit
            # dem rv_integral-Bug (final_run-Ära) weichen die Mengen ab.
            if _eta_has_rv is not None and not np.array_equal(_eta_has_rv, rv_good_mask):
                _n_f = int((rv_good_mask & ~_eta_has_rv).sum())
                _n_e = int((_eta_has_rv & ~rv_good_mask).sum())
                print(f"Hinweis: Inferenz-rv-Menge (eta) != Filterkategorien: "
                      f"{_n_f} nur Filter / {_n_e} nur Inferenz — rv_used folgt den "
                      f"Filterkategorien, eta bleibt None außerhalb der Inferenz-Menge.")
        else:
            # Neue Pipeline: Latents noise_estimate_exact/sampled. Ohne Noise Estimation
            # bleiben die eta-Felder leer (die Spalten entfallen), der Viewer blendet
            # sie aus.
            eta_mean, eta_std = (_by_star(a).to_numpy(dtype=float) for a in
                                 _eta_from_fit(parameters, samples, sd, _exact_rv, _sampled_rv))
        with np.errstate(invalid="ignore", divide="ignore"):
            log10_eta = np.log10(eta_mean)

        # ── KDE-Dichte & Maske ───────────────────────────────────────────────
        # Ohne Massen läuft alles (Maske, v_ref) über die Sterndichte; der
        # Viewer liest das aus meta.mask_kind.
        _kde_kw = dict(box_origin=BOX_ORIGIN, box_shape=BOX_SHAPE,
                       box_distances=BOX_DISTANCES,
                       star_x=star_x, star_y=star_y, star_z=star_z, smooth=KDE_SMOOTH)
        density = calculate_mask(**_kde_kw, masses=None)
        mask_level = cfg.get("mask_level")
        if has_masses:
            mask_kind    = "mass"
            mass_density = calculate_mask(**_kde_kw, masses=np.nan_to_num(mass))
            if mask_level is None:  # alte Configs tragen den Wert in posterior_plotting
                mask_level = parameters.get("posterior_plotting", {}).get(
                    "density_mask_level", 0.001)  # nicht jedes Parameterfile hat die Sektion
        else:
            mask_kind    = "stars"
            mass_density = density
            if mask_level is None:
                mask_level = MASK_PEAK_FRAC_NO_MASS * float(np.nanmax(density))
            print(f"Keine Massen — Maske über die Sterndichte, Level {mask_level:.3g} /pc³")
        mask_bool = mass_density > mask_level

        # ── Referenzrahmen & Bulk-Velocity ───────────────────────────────────
        norm  = np.sum(mass_density)
        v_ref = np.array([np.sum(mass_density * vx) / norm,
                          np.sum(mass_density * vy) / norm,
                          np.sum(mass_density * vz) / norm])

        # ── Curl & Divergenz (nur für die Colorbar-Fallbacks; der Viewer
        #    rechnet beides beim Laden aus vx/vy/vz nach) ───────────────────────
        dx, dy, dz = BOX_DISTANCES
        dvx_dx, dvx_dy, dvx_dz = np.gradient(vx, dx, dy, dz)
        dvy_dx, dvy_dy, dvy_dz = np.gradient(vy, dx, dy, dz)
        dvz_dx, dvz_dy, dvz_dz = np.gradient(vz, dx, dy, dz)
        divergence = dvx_dx + dvy_dy + dvz_dz
        curl_mag = np.sqrt((dvz_dy - dvy_dz)**2 + (dvx_dz - dvz_dx)**2 + (dvy_dx - dvx_dy)**2)
        std_mag  = np.sqrt(vx_std**2 + vy_std**2 + vz_std**2)

        # ── Residuen ─────────────────────────────────────────────────────────
        X, Y, Z = np.meshgrid(xyz[0], xyz[1], xyz[2], indexing="ij")
        pmra_field, pmdec_field, rv_field = gal_to_icrs(
            X.ravel(), Y.ravel(), Z.ravel(), vx.ravel(), vy.ravel(), vz.ravel())
        _interp_kw = dict(method="linear", bounds_error=False, fill_value=np.nan)
        _star_pts  = np.column_stack([star_x, star_y, star_z])
        _at = lambda f: RegularGridInterpolator(xyz, f.reshape(BOX_SHAPE), **_interp_kw)(_star_pts)
        pmra_residual  = np.abs(pmra  - _at(pmra_field))
        pmdec_residual = np.abs(pmdec - _at(pmdec_field))
        rv_residual    = np.abs(rv    - _at(rv_field))
        rv_residual[~rv_good_mask] = np.nan

        # Gewichtete Residuen.
        # taurus: Residuum / Katalogfehler (bewusst OHNE sigma_int — so wurden die
        #   alten Runs diagnostiziert); rv zusätzlich in Einheiten des eta-
        #   inflationierten Fehlers sigma·sqrt(eta).
        # claude: sigma_eff = sqrt(sigma_gaia² + sigma_int² [+ sigma_rv_jitter² auf
        #   rv]) wie in der Likelihood (PM via kappa·d nach mas/yr projiziert);
        #   INFERIERTE Werte (Prior-Dict in der Config) werden als Posterior-Mittel
        #   des jeweiligen Latents gelesen. sigma_rv_jitter ist rv-only.
        if REPO == "claude":
            KAPPA = 4.740470463533

            def _sigma_cfg(key):
                val = parameters["model"].get(key, 0.0)
                if isinstance(val, dict):
                    import nifty.re as jft
                    prior = jft.LogNormalPrior(val["mean"], val["std"], name=key, shape=())
                    val = float(np.mean([np.asarray(prior(s)) for s in samples]))
                    print(f"{key} inferiert -> Posterior-Mittel {val:.3f} km/s")
                return float(val)

            _si  = _sigma_cfg("sigma_int")
            _jit = _sigma_cfg("sigma_rv_jitter")
            _d_kpc     = star_dist / 1000.0
            _s_int_mas = _si / (KAPPA * _d_kpc)
            pmra_err_eff  = np.hypot(pmra_err,  _s_int_mas)
            pmdec_err_eff = np.hypot(pmdec_err, _s_int_mas)
            rv_err_eff    = np.hypot(np.hypot(rv_err, _si), _jit)
            print(f"weighted residuals: sigma_eff mit sigma_int = {_si:.3f} km/s, "
                  f"sigma_rv_jitter = {_jit:.3f} km/s")
        else:
            pmra_err_eff, pmdec_err_eff, rv_err_eff = pmra_err, pmdec_err, rv_err
        with np.errstate(invalid="ignore"):
            num.update({
                "pmra residual": pmra_residual, "pmdec residual": pmdec_residual,
                "rv residual": rv_residual,
                "pmra residual weighted": pmra_residual / pmra_err_eff,
                "pmdec residual weighted": pmdec_residual / pmdec_err_eff,
                "rv residual weighted": rv_residual / rv_err_eff,
                "rv residual eta weighted": rv_residual / (rv_err_eff * np.sqrt(eta_mean)),
                "eta": eta_mean, "eta std": eta_std, "log10 eta": log10_eta,
            })
        # rv_good (rv filtered by the inference mask) was dropped: it is just
        # "rv" for the stars where rv_used is true, so the viewer reproduces it
        # via the "RV used in inference" mask instead of a separate field.
        extra["rv_used"] = [bool(b) for b in rv_good_mask]
        print(f"v_ref = {v_ref}")
        print(f"Maskenvoxel (Default-Level {mask_level:.3g}): {int(mask_bool.sum())}")

        curl_min, curl_max = _minmax(curl_mag, mask_bool)
        div_min,  div_max  = _minmax(divergence, mask_bool)
        std_min,  std_max  = _minmax(std_mag, mask_bool)
        _params_dump, _params_note = _parameters_dump(run, parameters)
        print(f"run info: minisanity + parameters ({_params_note.split(',')[0]})")
        # Inferierte Amplituden-Spektren des Forward-Modells (Sample-Linien
        # + Mittel + Slope je Komponente) — None, wenn nicht rekonstruierbar
        # (der Viewer zeigt dann nur den FFT-Schätzer). S. _model_spectra.
        model_spectra = _model_spectra(parameters, samples)

        meta.update({
            "shape":      [nx, ny, nz],
            "spacing": [
                round(float(xyz[0][1]-xyz[0][0]), 3) if nx>1 else float(BOX_DISTANCES[0]),
                round(float(xyz[1][1]-xyz[1][0]), 3) if ny>1 else float(BOX_DISTANCES[1]),
                round(float(xyz[2][1]-xyz[2][0]), 3) if nz>1 else float(BOX_DISTANCES[2]),
            ],
            "extent": {
                "x": [round(float(xyz[0][0]),2), round(float(xyz[0][-1]),2)],
                "y": [round(float(xyz[1][0]),2), round(float(xyz[1][-1]),2)],
                "z": [round(float(xyz[2][0]),2), round(float(xyz[2][-1]),2)],
            },
            "v_ref":        [round(float(v),4) for v in v_ref],
            "voxel_volume": round(float(np.prod(BOX_DISTANCES)), 4),
            # Default-Maskenschwelle: Startwert des Viewer-Sliders UND fixe Maske
            # für das Energie-Integral. mask_kind sagt, worauf sie sich bezieht
            # ("mass" = M☉/pc³, "stars" = Sterne/pc³, wenn es keine Massen gibt).
            "mask_level":   float(mask_level),
            "mask_kind":    mask_kind,
            # KDE-Rezept der Dichten, damit der Viewer sie LIVE neu rechnen kann
            # (Bandbreite, Sterngruppen). `spacing` = Schrittweite des Auswerte-
            # gitters (Feldknoten) — der Viewer liest sie, statt eine Konvention zu
            # raten (s. CLAUDE.md, Bugfix Juli 2026).
            "kde": {
                "smooth":    float(KDE_SMOOTH),
                "origin":    [float(v) for v in BOX_ORIGIN],
                "shape":     [int(v) for v in BOX_SHAPE],
                "distances": [float(v) for v in BOX_DISTANCES],
                "spacing":   _kde_eval_spacing(BOX_SHAPE, BOX_DISTANCES),
            },
            **({"model_spectra": model_spectra} if model_spectra else {}),
            # Fallbacks für leere Masken (der Viewer rechnet Auto-Ranges live)
            "curl_min": round(curl_min,5), "curl_max": round(curl_max,5),
            "div_min":  round(div_min,5),  "div_max":  round(div_max,5),
            "std_min":  round(std_min,4),  "std_max":  round(std_max,4),
            # Technische Run-Info für das Info-Menü (Taste I) des Viewers:
            # letzter minisanity-Block + der Konfigurations-Dump des Runs.
            "run_info": {
                "minisanity": _minisanity_tail(run),
                "parameters": _params_dump,
                "parameters_note": _params_note,
            },
        })
        # Nur vx/vy/vz + Streuungen gehen mit — Positionen, Indizes, curl/div und
        # die beiden KDE-Dichten rekonstruiert der Viewer exakt (_hydrateVoxels,
        # _seedKdeDensities). Reihenfolge C-Order über (ix,iy,iz).
        voxels = {k: _q16(a) for k, a in
                  (("vx", vx), ("vy", vy), ("vz", vz),
                   ("std_x", vx_std), ("std_y", vy_std), ("std_z", vz_std))}
        _rs = _run_spread_for(BOX_ORIGIN, BOX_SHAPE, BOX_DISTANCES, mask_bool)
        if _rs:
            _rs_cols, meta["run_spread"] = _rs
            voxels.update({k: _q16(a) for k, a in _rs_cols.items()})

    # ── Sterne als Spalten ───────────────────────────────────────────────────
    # Ein Array pro Größe statt eines Objekts pro Stern: die ~37 Schlüsselnamen
    # standen sonst in JEDEM Stern (222 von 373 KB bei test_no_sigma). Leere
    # Spalten (z. B. eta in der claude-Pipeline, Residuen ohne Feld) entfallen.
    stars = {"source_id": [_sid(v) for v in source_id]}
    for k, a in num.items():
        vals = [_f(v) for v in a]
        if any(v is not None for v in vals):
            stars[k] = vals
    for k, raw in star_cats.items():
        vals = [_cat(v) for v in raw]
        if any(v is not None for v in vals):
            stars[k] = vals
    stars.update(extra)
    meta["star_color_fields"] = [f for f in STAR_COLOR_FIELDS if f in stars]
    n_used = sum(extra.get("rv_used", []))
    print(f"Sterne: {n_st}"
          + (f",  im Fit: {sum(extra['fit_used'])}" if "fit_used" in extra else "")
          + (f",  rv im Fit: {n_used}" if run else "")
          + ("" if has_masses else ",  ohne Massen"))

    out = {"name": name, "meta": meta, "stars": stars}
    if voxels is not None:
        out["voxels"] = voxels
    return out


# =============================================================================
# Referenz-Objekte (global, feld-unabhängig)
# =============================================================================

_region_raw = {
    "Lupus":      (-21.80,   8.99, 0.16, -23.40, -10.55,  0.16),
    "Ophiuchus":  ( -7.12,  19.48, 0.14, -24.13, -10.12, -7.82),
    "Chamaeleon": (-56.42, -14.67, 0.20, -20.54,  -6.61, 10.06),
    "Perseus":    (158.45, -20.74, 0.29,  11.31,  -2.71, 10.30),
    "Orion":      (-151.64,-18.44, 0.39,   0.87,   0.49, 23.14),
    "lambda Ori": (-165.46,-11.39, 0.40,   2.30,   0.27, 25.48),
}
_region_color = {
    "Lupus":"#5be8a0","Ophiuchus":"#43c9b0","Chamaeleon":"#7ce06a",
    "Perseus":"#ffb454","Orion":"#ff6b9d","lambda Ori":"#ff9d54",
}
region_objects = []
for nm,(l,b,dkpc,pml,pmb,vr) in _region_raw.items():
    pos,uvw = _region_kinematics(l,b,dkpc*1000,pml,pmb,vr)
    region_objects.append({"name":nm,"type":"region","pos":pos,"uvw":uvw,"color":_region_color[nm]})

_taurus_pos,_taurus_uvw = _region_kinematics(171.67,-15.46,130,21.85,-9.69,14.91)
taurus_object = {"name":"Taurus","type":"region","pos":_taurus_pos,"uvw":_taurus_uvw,"color":"#7fd9ff"}

_position_only_raw = {
    "Musca":            (301.5, -9.0,  171.0, "#5be8a0"),
    "Corona Australis": (359.9, -17.8, 150.0, "#c98cff"),
    "Pipe":             (0.0,    3.4,  150.0, "#8cc9ff"),
}
position_only_objects = [
    {"name":nm,"type":"position_only","pos":[round(p,2) for p in _gal_lbd_to_xyz(l,b,dpc)],"color":col}
    for nm,(l,b,dpc,col) in _position_only_raw.items()
]

_shell_center = _gal_lbd_to_xyz(161.1,-22.7,218.0)
shell_object = {"name":"Per-Tau Shell","type":"shell",
                "center":[round(c,2) for c in _shell_center],"radius":78.0,"color":"#9d8cff"}

_oe_center = _gal_lbd_to_xyz(-160.0,-20.0,280.0)
orion_eridanus_object = {"name":"Orion-Eridanus Superbubble (approx.)","type":"ellipsoid_shell",
                         "center":[round(c,2) for c in _oe_center],
                         "semi_axes":[125.0,100.0,100.0],"tilt_deg":32.0,"color":"#ff8c5a"}

sun_object = {"name":"Sun","type":"sun","pos":[0.0,0.0,0.0],"color":"#ffd24a"}

# Local Bubble
_lb_path = _find_asset("local_bubble_shell_points.npz")
local_bubble_object = None
if _lb_path is not None:
    import base64
    _lb_npz = np.load(_lb_path)
    # Kompaktes 16-Bit-Format (analog zur Dustmap-q8): statt xyz-Float-Listen als
    # JSON (~1.4 MB) werden die Schalenpunkte je Stufe uint16-quantisiert über
    # eine gemeinsame Bounding-Box und als base64 abgelegt (~0.5 MB, ~2.7× kleiner).
    # Der Viewer (_decodeLbubbleLevel) dequantisiert zurück nach pc.
    _lb_arrs = {int(k.split("_")[1]): np.asarray(_lb_npz[k], dtype=np.float64)
                for k in _lb_npz.files}
    _all = np.concatenate([a for a in _lb_arrs.values()]) if _lb_arrs else np.zeros((0, 3))
    _mn = _all.min(axis=0); _mx = _all.max(axis=0)
    _span = np.where(_mx > _mn, _mx - _mn, 1.0)
    _levels_q16 = {}
    for k, a in sorted(_lb_arrs.items()):
        q = np.round((a - _mn) / _span * 65535.0).clip(0, 65535).astype("<u2")  # (n,3) interleaved xyz
        _levels_q16[str(k)] = base64.b64encode(q.tobytes()).decode("ascii")
    local_bubble_object = {"name": "Local Bubble", "type": "point_cloud", "color": "#6fd6ff",
                           "bbox": {"min": [round(float(v), 3) for v in _mn],
                                    "max": [round(float(v), 3) for v in _mx]},
                           "levels_q16": _levels_q16}
    print(f"Local Bubble: {len(_lb_arrs)} Stufen (NSIDE {sorted(_lb_arrs)}), 16-bit kompakt")
else:
    print("Hinweis: local_bubble_shell_points.npz in keinem Asset-Verzeichnis gefunden.")

# Dustmap — kompaktes 8-Bit-Format (Juli 2026): Der Staub liegt auf einem
# regulären Gitter, also werden KEINE xyz/val-Listen mehr exportiert (~60 MB
# JSON), sondern EIN dichtes Uint8-Array als base64 (~8 MB): 0 = unter Cutoff,
# 1..255 = log-quantisiert zwischen val_cut und val_max. Der Viewer
# (buildDustCloud, seit Aug 2026 Raymarching) lädt das Array als 3D-Textur
# (grid.origin/spacing/shape = Geometrie) und dequantisiert im Shader. Werte
# über val_max (99.5. Perzentil) clampen auf 255.
_dust_path = _find_asset("dustmap_edenhofer.npz")
dustmap_object = None
if _dust_path is not None:
    import base64
    _dz = np.load(_dust_path)
    _dens = _dz["density"].astype(np.float32)
    _d_origin = _dz["origin"].astype(float)
    _d_spacing = _dz["spacing"].astype(float)
    _finite = np.isfinite(_dens)
    if _finite.any():
        _vmax = float(np.nanpercentile(_dens[_finite], 99.5))
        _cut  = float(np.nanpercentile(_dens[_finite], 60.0))
        _sel = _finite & (_dens > _cut) & (_dens > 0)
        _q = np.zeros(_dens.shape, dtype=np.uint8)
        _t = (np.log(_dens[_sel]) - np.log(_cut)) / (np.log(_vmax) - np.log(_cut))
        _q[_sel] = 1 + np.round(np.clip(_t, 0.0, 1.0) * 254).astype(np.uint8)
        _b64 = base64.b64encode(_q.ravel(order="C").tobytes()).decode("ascii")
        dustmap_object = {"name":"","type":"dust_cloud",
                          "grid":{"origin":[float(v) for v in _d_origin],
                                  "spacing":[float(v) for v in _d_spacing],
                                  "shape":[int(v) for v in _dens.shape]},
                          "q8":_b64,
                          "val_cut":float(_cut),"val_max":round(_vmax,4),
                          "spacing":round(float(_d_spacing[0]),2),
                          "color":"#c8a86a"}
        print(f"Dustmap: {int(_sel.sum())} Voxel > Cutoff, "
              f"Gitter {_dens.shape} als q8/base64 ({len(_b64)/1e6:.1f} MB).")
else:
    print("Hinweis: dustmap_edenhofer.npz in keinem Asset-Verzeichnis gefunden.")

reference_objects = {
    "sun": sun_object, "taurus": taurus_object, "shell": shell_object,
    "orion_eridanus": orion_eridanus_object,
    "regions": region_objects, "extra_clouds": position_only_objects,
    "citations": [
        "Per-Tau Shell (Zentrum + Radius, deren Table 1): Bialy et al. 2021 (arXiv:2109.09763)",
        "Regionen & Taurus Kinematik: Zhou, Li & Chen 2025, arXiv:2509.18496",
        "Local Bubble: Pelgrims et al. 2020, A&A 636, A17 (doi:10.7910/DVN/RHPVNC)",
        "Orion-Eridanus (Näherung): Joubaud et al. 2020; Pon et al. 2014/2016; Bally 2008",
        "Musca/CrA/Pipe: Zucker et al. 2020/2021 (arXiv:2109.09765)",
    ],
}
if local_bubble_object: reference_objects["local_bubble"] = local_bubble_object
if dustmap_object:
    reference_objects["dustmap"] = dustmap_object
    reference_objects["citations"].append(
        "Dustmap: Edenhofer et al. 2024, A&A 685, A82 (arXiv:2308.01295)")


# =============================================================================
# Felder verarbeiten und JSON zusammenbauen
# =============================================================================

datasets = [process_dataset(cfg) for cfg in DATASETS]
_names = [d["name"] for d in datasets]
if len(set(_names)) != len(_names):
    sys.exit(f"DATASETS: Namen müssen eindeutig sein (Viewer-Settings hängen daran): {_names}")

# Format 2: alle Datensätze + die gemeinsamen Referenz-Objekte. Der Viewer liest
# zusätzlich das alte flache Format (meta/voxels|voxel_columns/real_stars).
data = {
    "format":            2,
    "datasets":          datasets,
    "reference_objects": reference_objects,
}

json_str = json.dumps(data, separators=(',',':'))

if SAVE_JSON:
    with open(JSON_OUTPUT, "w", encoding="utf-8") as f: f.write(json_str)
    print(f"JSON: {JSON_OUTPUT}  ({os.path.getsize(JSON_OUTPUT)/1e6:.1f} MB)")

# =============================================================================
# HTML einbetten
# =============================================================================

def _strip_comment_lines(html):
    """Ganze //-Kommentarzeilen aus dem Haupt-<script> entfernen (~160 KB).

    Sicher, weil nur Zeilen fallen, die mit // BEGINNEN: ein normales JS-String-
    Literal kann nicht über Zeilen laufen, und in den mehrzeiligen Template-
    Literalen (GLSL-Shader) sind solche Zeilen ebenfalls Kommentare. Das
    Template selbst bleibt kommentiert; tests/make_test.py backt mit derselben
    Funktion, die Tests laufen also auf genau dieser Fassung.
    """
    out, in_script = [], False
    for line in html.split("\n"):
        t = line.strip()
        if t == "<script>":
            in_script = True
        elif t.startswith("</script>"):
            in_script = False
        if in_script and t.startswith("//"):
            continue
        out.append(line)
    return "\n".join(out)

with open(HTML_TEMPLATE, encoding="utf-8") as f: html = _strip_comment_lines(f.read())
PLACEHOLDER = "/* __EMBEDDED_DATA__ */"
DATA_BLOCK  = f"const EMBEDDED_DATA = {json_str};"
if PLACEHOLDER not in html:
    print(f"FEHLER: Platzhalter nicht in {HTML_TEMPLATE}!"); exit(1)
html = html.replace(PLACEHOLDER, DATA_BLOCK)
if SAVE_HTML_DUST:   # volle Fassung: Dustmap + alle Local-Bubble-Stufen
    with open(HTML_OUTPUT_DUST, "w", encoding="utf-8") as f: f.write(html)
    print(f"Gespeichert: {HTML_OUTPUT_DUST}  ({os.path.getsize(HTML_OUTPUT_DUST)/1e6:.2f} MB)")

# Kompakte Fassung (immer): ohne Dustmap. Nach der Dustmap ist die Local Bubble
# der größte Brocken: die feinen NSIDE-Stufen machen den Löwenanteil ihrer
# Punkte aus, behalten werden nur die zwei GRÖBSTEN. Der Viewer leitet den
# Detail-Slider aus den vorhandenen Stufen ab (refreshLocalBubbleSlider →
# lbubbleNsides) und klemmt einen gespeicherten, jetzt zu großen Index fest —
# es braucht also keine Sonderbehandlung auf der Viewer-Seite.
ro_nd = {k:v for k,v in reference_objects.items() if k!="dustmap"}
_lb_nd = ro_nd.get("local_bubble")
if _lb_nd and _lb_nd.get("levels_q16"):
    _keep = sorted(_lb_nd["levels_q16"], key=int)[:COMPACT_LB_LEVELS]
    ro_nd["local_bubble"] = dict(
        _lb_nd, levels_q16={k: _lb_nd["levels_q16"][k] for k in _keep})
    print(f"Kompakt: Local Bubble nur NSIDE {_keep} "
          f"(von {sorted(_lb_nd['levels_q16'], key=int)})")
d_nd  = dict(data, reference_objects=ro_nd)
js_nd = json.dumps(d_nd, separators=(',',':'))
html_nd = html.replace(DATA_BLOCK, f"const EMBEDDED_DATA = {js_nd};")
with open(HTML_OUTPUT, "w", encoding="utf-8") as f: f.write(html_nd)
print(f"Gespeichert: {HTML_OUTPUT}  ({os.path.getsize(HTML_OUTPUT)/1e6:.2f} MB)")
