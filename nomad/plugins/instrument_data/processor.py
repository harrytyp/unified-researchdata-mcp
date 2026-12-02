"""
Instrument Data Processor — shared normalizer module for TGA/DMA/FTIR/MS.

This module contains the core processing logic that's used by:
1. The NOMAD normalizer (triggered via entry normalize())
2. The poller script (nomad_processor.py)

Functions are self-contained so they can be called from any context.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("instrument-processor")

# ── Benachrichtigungen ───────────────────────────────────────────────────────
# Die Mails verschickt die Antrags-App (sie kennt Mailkonto, Empfaenger und
# Texte und kann den fertigen Eintrag lesen). Der Prozessor meldet nur, dass ein
# Upload fertig ist - oder dass die Verarbeitung gescheitert ist.
TGA_FORMS_URL = os.environ.get("TGA_FORMS_URL", "http://tga-forms:8090")
TGA_INTERNAL_SECRET = os.environ.get("STORAGE_SECRET", "")


def notify_processing_done(upload_id: str, error: str = "") -> bool:
    """Melde der Antrags-App, dass ein Upload verarbeitet ist (best effort).

    Nie blockierend und nie werfend: die Verarbeitung darf nicht daran scheitern,
    dass die App gerade nicht erreichbar ist oder die Mails noch nicht
    eingerichtet sind.
    """
    if not TGA_FORMS_URL or not upload_id:
        return False
    import json as _json
    import urllib.request
    body = _json.dumps({"upload_id": str(upload_id), "error": error or ""}).encode()
    req = urllib.request.Request(
        TGA_FORMS_URL.rstrip("/") + "/internal/notify/results-ready",
        data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "X-TGA-Secret": TGA_INTERNAL_SECRET})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status in (200, 202)
    except Exception as exc:
        logger.warning(f"Notification for {upload_id} not delivered: {exc}")
        return False

# Import from sibling modules
from instrument_data.parser import detect_format, parse_file, extract_tga_metadata
from instrument_data.elabftw_client import ElabftwClient


# ── Configuration ────────────────────────────────────────────────────────────


DEFAULT_ELABFTW_URL = "https://elntest.ub.tum.de/api/v2"
DEFAULT_ELABFTW_TEAM = 29
DEFAULT_NOMAD_URL = "https://researchmcp.duckdns.org/nomad-oasis"


# ── Signal helpers ───────────────────────────────────────────────────────────


def _find_signal(signals: Dict, candidates: List[str]) -> Optional[str]:
    """Find a signal key by checking candidates and substring matching."""
    for c in candidates:
        if c in signals:
            return c
    for k in signals:
        for c in candidates:
            if c in k.lower():
                return k
    return None


def _assign_step(temp: float) -> str:
    """Assign a chemical interpretation to a mass loss step by temperature."""
    if temp < 150:
        return "moisture / solvent evaporation"
    elif temp < 250:
        return "low molecular weight volatiles"
    elif temp < 400:
        return "side-chain / oligomer degradation"
    elif temp < 600:
        return "main polymer backbone degradation"
    elif temp < 800:
        return "carbonization / char formation"
    return "high-temperature residue decomposition"


# ── Computation ──────────────────────────────────────────────────────────────


def compute_tga(signals: Dict[str, List[float]],
                metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Compute TGA results from parsed signal data.

    Args:
        signals: Dict of signal_name -> list of float values
        metadata: Dict of parsed metadata fields

    Returns:
        Dict with 'summary' (onset, residue, Td5, Td10, dtg_max) and
        'steps' (list of mass loss step dicts) and '_signals' for plotting.
    """
    result: Dict[str, Any] = {"steps": [], "summary": {}}
    temp_key = _find_signal(signals, ["temperature", "temp", "t"])
    mass_key = _find_signal(signals, ["weight", "mass", "mg", "weight_%", "wt_%"])
    if not temp_key or not mass_key:
        return result

    temp = np.array(signals[temp_key], dtype=float)
    mass = np.array(signals[mass_key], dtype=float)
    valid = np.isfinite(temp) & np.isfinite(mass)
    temp, mass = temp[valid], mass[valid]
    if len(temp) < 5:
        return result

    mass_max = np.nanmax(mass)
    mass_pct = (mass / mass_max) * 100 if mass_max > 1 else mass * 100
    dtg = np.gradient(mass_pct, temp)

    # ── Onset ──
    steepest_idx = int(np.argmin(dtg))
    if 5 <= steepest_idx <= len(temp) - 5:
        t0, m0 = temp[steepest_idx], mass_pct[steepest_idx]
        baseline_end = np.mean(mass_pct[-len(mass_pct)//10:])
        if abs(dtg[steepest_idx]) > 1e-10:
            onset = t0 + (baseline_end - m0) / dtg[steepest_idx]
            result["summary"]["onset_temperature_c"] = round(float(onset), 1)

    # ── Residue ──
    residue = mass_pct[-1] if len(mass_pct) > 0 else 0
    result["summary"]["residue_mass_pct"] = round(float(residue), 2)

    # ── Td5 / Td10 ──
    for label, target in [("mass_loss_5pct", 95), ("mass_loss_10pct", 90)]:
        if mass_pct[0] >= target:
            idx = np.where(mass_pct <= target)[0]
            if len(idx) > 0:
                result["summary"][label] = round(float(temp[idx[0]]), 1)

    # ── DTG max ──
    if len(dtg) > 0:
        result["summary"]["dtg_max"] = round(float(np.min(dtg)), 3)

    # ── Mass loss steps via DTG peak detection ──
    if len(dtg) > 20:
        dtg_smooth = np.convolve(dtg, np.ones(5)/5, mode="same")
        threshold = np.std(dtg_smooth) * 1.5
        # Find peaks (local minima in DTG = max mass loss rate)
        peak_indices = []
        for i in range(5, len(dtg_smooth) - 5):
            if dtg_smooth[i] < -threshold and dtg_smooth[i] == np.min(dtg_smooth[max(0, i-5):min(len(dtg_smooth), i+6)]):
                # Avoid nearby peaks
                if not peak_indices or i - peak_indices[-1] > 10:
                    peak_indices.append(i)

        prev_end = 0
        steps = []
        for idx in peak_indices:
            peak_temp = temp[idx]
            start_idx = max(prev_end, idx - 20)
            for j in range(idx, start_idx, -1):
                if j <= 0 or dtg_smooth[j] >= -threshold * 0.1:
                    start_idx = j
                    break
            end_idx = min(len(dtg) - 1, idx + 20)
            for j in range(idx, end_idx):
                if j >= len(dtg_smooth) - 1 or dtg_smooth[j] >= -threshold * 0.1:
                    end_idx = j
                    break
            mass_start = mass_pct[min(start_idx, len(mass_pct)-1)]
            mass_end = mass_pct[min(end_idx, len(mass_pct)-1)]
            ml = (mass_start - mass_end) / np.nanmax(mass_pct) * 100 if np.nanmax(mass_pct) > 0 else 0
            steps.append({
                "peak_temperature_c": round(float(peak_temp), 1),
                "mass_loss_pct": round(float(ml), 2),
                "assignment": _assign_step(peak_temp),
            })
            prev_end = end_idx
        if steps:
            result["steps"] = steps
            result["summary"]["mass_loss_steps"] = len(steps)
            result["summary"]["total_mass_loss_pct"] = round(
                sum(s.get("mass_loss_pct", 0) for s in steps), 1)

    # Store processed signals for plotting
    result["_signals"] = {
        "temperature": temp.tolist(),
        "mass_pct": mass_pct.tolist(),
        "dtg": dtg.tolist(),
    }
    return result


# ── DTG cleaning (the lab's recipe) ──────────────────────────────────────────
# DTG is the noisy one: it is a derivative, so instrument noise on a nearly flat
# mass signal becomes wild spikes, and ln(dα/dt) blows that up further. The lab
# cleans it by hand in a notebook with exactly this recipe, and the figures in
# older reports come from it. Kept here so a curve out of the pipeline is
# comparable with those.
DTG_SPAN = 50      # EWMA span, run forward and backward and averaged
DTG_DELTA = 0.01   # |raw - smoothed| above this counts as noise


def _ewma(values: np.ndarray, span: int) -> np.ndarray:
    """pandas' Series.ewm(span=span).mean() (adjust=True) in plain numpy.

    Same numbers as the notebook this comes from, without pandas becoming a
    dependency of the plugin.
    """
    alpha = 2.0 / (span + 1.0)
    out = np.empty(len(values), dtype=float)
    num = 0.0
    den = 0.0
    for i, value in enumerate(values):
        num = value + (1.0 - alpha) * num
        den = 1.0 + (1.0 - alpha) * den
        out[i] = num / den
    return out


def _ewma_forward_backward(values: np.ndarray, span: int) -> np.ndarray:
    """Forward and backward EWMA, averaged - no phase shift to one side.

    A one-sided EWMA lags the curve, which would move every peak temperature;
    averaging both directions keeps the peaks where they are.
    """
    forward = _ewma(values, span)
    backward = _ewma(values[::-1], span)[::-1]
    return (forward + backward) / 2.0


def _fill_gaps(values: np.ndarray) -> np.ndarray:
    """Linear interpolation between the kept points, flat at both ends.

    np.interp clamps outside the known range, which is exactly the forward-/
    backward-fill the manual recipe does after interpolating.
    """
    idx = np.arange(len(values))
    good = np.isfinite(values)
    if not good.any():
        return values
    if good.sum() == 1:
        return np.full(len(values), values[good][0])
    filled = values.copy()
    filled[~good] = np.interp(idx[~good], idx[good], values[good])
    return filled


def clean_dtg(dtg, span: int = DTG_SPAN, delta: float = DTG_DELTA):
    """Smooth and clean a DTG curve. Returns (cleaned, smoothed) or (None, None).

    Outliers are removed, not clamped: a point far off the smoothed curve *is*
    the noise that has to go, and keeping its value would only move the spike.
    The gaps are filled back in so the curve stays continuous.
    """
    if dtg is None:
        return None, None
    raw = np.asarray(dtg, dtype=float)
    if raw.size < 3:
        return None, None
    raw = np.where(np.isfinite(raw), raw, np.nan)
    if not np.isfinite(raw).any():
        return None, None
    raw = _fill_gaps(raw)          # the EWMA needs a gap-free input
    smooth = _ewma_forward_backward(raw, span)
    cleaned = raw.copy()
    cleaned[np.abs(raw - smooth) > delta] = np.nan
    return _fill_gaps(cleaned), smooth


def _gradient_vs(values: np.ndarray, axis: np.ndarray):
    """d(values)/d(axis) on a strictly increasing axis, or None.

    The axis has to be monotonic and free of repeats: a TGA run starts with an
    isotherm, so the temperature array holds long runs of identical values and
    np.gradient divides by zero there. On a real export that produced a -2000
    spike and NaNs; the repeats are dropped here instead.
    """
    if len(values) != len(axis) or len(values) < 3:
        return None
    keep = np.concatenate(([True], np.diff(axis) > 0))
    if keep.sum() < 3:
        return None
    return np.gradient(values[keep], axis[keep])


def dtg_clean_parameters(temperature, dtg, span: Optional[int] = None,
                         delta: Optional[float] = None):
    """Window and threshold for clean_dtg, derived from the curve itself.

    Both depend on the measurement: sampling density, heating rate, noise level
    and how wide the degradation peak is. The notebook's fixed values (a window
    of 50 points, delta 0.01) only fit its own export - on a denser one the same
    50 points are a much narrower temperature window, and an absolute threshold
    does not know whether the signal is 0.1 or 10 units tall.

    Derived here:
      * window  - a tenth of the main peak's half-width, i.e. small compared to
        the feature it must not distort, expressed in points via the actual
        spacing.
      * threshold - the larger of three robust noise sigmas (1.4826 x MAD of the
        residual of a short smoothing) and 2% of the peak height. The noise term
        keeps a noisy run from being over-smoothed, the peak term keeps the
        peak itself from being flagged as an outlier (a smoother attenuates a
        peak slightly; that attenuation must stay below the threshold).

    Returns (span_points, delta); both None-safe: without usable input it falls
    back to the notebook's values.
    """
    curve = np.asarray([v for v in np.asarray(dtg, dtype=float)
                        if np.isfinite(v)], dtype=float)
    if curve.size < 5:
        return (span or DTG_SPAN), (delta if delta is not None else DTG_DELTA)
    # Robust peak: a 99.5th percentile instead of the maximum, so a handful of
    # spikes at the start of a run cannot set the scale (and with it delta).
    peak = float(np.percentile(np.abs(curve), 99.5)) or 1.0

    if span is None:
        base = _ewma_forward_backward(curve, max(int(round(0.02 * len(curve))), 3))
        peak_idx = int(np.argmax(np.abs(curve)))
        half = peak / 2.0
        # Half-width of the main peak: walk out from its tip until the curve
        # drops below half height (either side, in samples).
        left = peak_idx
        while left > 0 and abs(curve[left]) >= half:
            left -= 1
        right = peak_idx
        while right < len(curve) - 1 and abs(curve[right]) >= half:
            right += 1
        fwhm = max(right - left, 3)
        span = int(min(max(round(fwhm / 10.0), 5), 200))

    if delta is None:
        short = max(int(round(0.02 * len(curve))), 3)
        resid = curve - _ewma_forward_backward(curve, short)
        mad = float(np.median(np.abs(resid - np.median(resid))))
        noise = 1.4826 * mad
        delta = max(3.0 * noise, 0.02 * peak)
    return span, delta


def dtg_for_plot(sig: Dict[str, Any]):
    """The DTG curve to clean and plot, or None.

    The curve is differentiated from the mass against time (d%/dt), not taken
    from the export's "Deriv. Weight_% / °C" column. Measured on a real export,
    the instrument column is unusable as a DTG curve: a derivative with respect
    to temperature has no meaning while the temperature is held, and this run
    holds at 400 °C (values -368 ... +155 there, robust peak 117 against 6.2 for
    the derived curve; cleaning it kept 26% of the peak and put it at 400 °C
    instead of 336 °C). Per minute is also the comparable unit: the lab compares
    runs at 1/5/10 K/min in one figure, and a per-°C curve shifts with the
    heating rate. The instrument's own column stays in the entry as
    result_dtg_signal.

    Time is preferred as the axis because it is monotonic by construction;
    against the temperature axis np.gradient divides by zero on the isotherms.
    If the export has no mass signal, the instrument's DTG is used as it is.
    """
    temp = sig.get("temperature") or []
    time = sig.get("time") or []
    dtg = sig.get("dtg") or []
    if len(temp) > 2:
        for key in ("mass_pct", "mass_mg"):
            mass = sig.get(key) or []
            if len(mass) != len(temp):
                continue
            m = np.asarray(mass, dtype=float)
            if key == "mass_mg" and np.nanmax(m):
                m = m / np.nanmax(m) * 100.0
            for axis in (time, temp):
                if len(axis) == len(m):
                    grad = _gradient_vs(m, np.asarray(axis, dtype=float))
                    if grad is not None:
                        return grad
    if len(dtg) > 2 and len(dtg) == len(temp):
        return np.asarray(dtg, dtype=float)
    return None


# ── Plot generation ──────────────────────────────────────────────────────────


def generate_plot(signals: Dict[str, List[float]],
                  computed: Dict[str, Any]) -> Optional[bytes]:
    """Generate a 2-panel TGA plot (TG + DTG).

    Returns PNG bytes or None on failure.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    sigs = computed.get("_signals", {})
    if not sigs:
        # Build from raw signals
        temp_key = _find_signal(signals, ["temperature", "temp", "t"])
        mass_key = _find_signal(signals, ["weight", "mass", "mg", "weight_%", "wt_%"])
        if not temp_key or not mass_key:
            return None
        temp = np.array(signals[temp_key], dtype=float)
        mass = np.array(signals[mass_key], dtype=float)
        valid = np.isfinite(temp) & np.isfinite(mass)
        temp, mass = temp[valid], mass[valid]
        if len(temp) < 5:
            return None
        mass_pct = (mass / np.nanmax(mass)) * 100
        dtg_val = np.gradient(mass_pct, temp)
        sigs = {"temperature": temp, "mass_pct": mass_pct, "dtg": dtg_val}
    else:
        temp = np.array(sigs["temperature"])
        mass_pct = np.array(sigs["mass_pct"])
        dtg_val = np.array(sigs["dtg"])

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10, 8), sharex=True)
    # TG panel
    ax1.plot(temp, mass_pct, "b-", lw=1.2, label="TG")
    ax1.set_ylabel("Mass (%)")
    ax1.grid(True, alpha=0.3)
    ax1.legend()
    onset = computed.get("summary", {}).get("onset_temperature_c")
    if onset:
        ax1.axvline(x=onset, color="gray", ls="--", alpha=0.5)
    # DTG panel: raw faint behind, cleaned in front - the cleaning drops
    # points, so keeping both makes the difference visible instead of hiding it.
    cleaned_dtg, _ = clean_dtg(dtg_val)
    if cleaned_dtg is not None:
        ax2.plot(temp, dtg_val, "r-", lw=0.8, alpha=0.35, label="DTG (raw)")
        ax2.plot(temp, cleaned_dtg, "r-", lw=1.2, label="DTG (smoothed)")
    else:
        ax2.plot(temp, dtg_val, "r-", lw=1.2, label="DTG")
    ax2.set_xlabel("Temperature (°C)")
    ax2.set_ylabel("dm/dT (%/°C)")
    ax2.grid(True, alpha=0.3)
    ax2.legend()
    # Annotation
    residue = computed.get("summary", {}).get("residue_mass_pct")
    if residue:
        ax1.annotate(f"Residue: {residue}%", xy=(temp[-1], mass_pct[-1]),
                     fontsize=9, color="green",
                     xytext=(5, 5), textcoords="offset points")
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


# ── elabFTW push ─────────────────────────────────────────────────────────────


def push_tga_to_elabftw(
    elab_item_id: int,
    sample_name: str,
    signals: Dict[str, List[float]],
    computed: Dict[str, Any],
    nomad_url: str,
    plot_png: Optional[bytes] = None,
    elabftw_api_url: str = DEFAULT_ELABFTW_URL,
    elabftw_api_key: str = "",
    elabftw_team: int = DEFAULT_ELABFTW_TEAM,
    upload_id: str = "",
) -> Tuple[bool, str]:
    """Push TGA results to an elabFTW item.

    Args:
        elab_item_id: elabFTW item ID
        sample_name: Sample name
        signals: Parsed signal data
        computed: Computed TGA results
        nomad_url: URL to the NOMAD upload
        plot_png: Optional PNG bytes for the plot
        elabftw_api_key: elabFTW API key
        elabftw_team: elabFTW team ID

    Returns:
        (success, elabftw_url)
    """
    if not elabftw_api_key:
        return False, ""

    elab = ElabftwClient(
        api_url=elabftw_api_url,
        api_key=elabftw_api_key,
        team=elabftw_team,
    )
    elab.set_item_running(elab_item_id)

    # Upload plot and build download URL
    plot_url = ""
    if plot_png:
        plot_tmp = Path(f"/tmp/{elab_item_id}_plot.png")
        plot_tmp.write_bytes(plot_png)
        try:
            elab.upload_file_to_item(elab_item_id, str(plot_tmp))
        except Exception:
            pass
        # Query uploads list for long_name (elabFTW returns empty body on upload)
        try:
            import requests as _req
            resp = _req.get(
                f"{elabftw_api_url}/items/{elab_item_id}/uploads",
                headers={"Authorization": elabftw_api_key},
                timeout=15,
            )
            if resp.status_code == 200:
                for upl in (resp.json() or []):
                    if upl.get("real_name", "").endswith(".png"):
                        name = upl.get("real_name", "plot.png")
                        long_name = upl.get("long_name", "")
                        storage = upl.get("storage", 1)
                        if long_name:
                            plot_url = f"app/download.php?name={name}&f={long_name}&storage={storage}"
                            break
        except Exception:
            pass
        if plot_tmp.exists():
            plot_tmp.unlink()

    # Push results via the elabFTW client method
    try:
        ok = elab.push_tga_results_to_item(
            item_id=elab_item_id,
            sample_name=sample_name,
            signals=signals,
            computed=computed,
            nomad_url=nomad_url,
            plot_url=plot_url,
        )
    except Exception:
        ok = False

    if ok:
        elab_url = f"{elabftw_api_url.rstrip('/api/v2')}/database.php?mode=view&id={elab_item_id}"
        return True, elab_url
    return False, ""


# ── File processing (main entry point) ───────────────────────────────────────


def process_tga_file(
    filepath: str,
    elab_item_id: Optional[int] = None,
    sample_name: str = "Unknown",
    upload_id: str = "",
    nomad_url: str = "",
    elabftw_api_key: str = "",
    elabftw_team: int = DEFAULT_ELABFTW_TEAM,
) -> Dict[str, Any]:
    """Process a TGA CSV/TXT file end-to-end: parse → compute → plot → push.

    This is the main entry point for both the poller and the NOMAD normalizer.

    Args:
        filepath: Path to the CSV/TXT file
        elab_item_id: Optional elabFTW item ID to push results to
        sample_name: Fallback sample name
        upload_id: NOMAD upload ID (for building URLs)
        nomad_url: NOMAD base URL
        elabftw_api_key: elabFTW API key (required for push)

    Returns:
        Dict with processing result
    """
    result = {"file": filepath, "status": "pending", "sample_name": sample_name}

    path = Path(filepath)
    if not path.exists():
        return {"status": "error", "reason": "file_not_found"}

    # 1. Detect format
    fmt = detect_format(str(path))
    if not fmt:
        return {"status": "skipped", "reason": "unknown_format"}

    # 2. Parse
    try:
        parsed = parse_file(str(path))
    except Exception as e:
        return {"status": "error", "reason": f"parse_error: {e}"}

    signals = parsed.get("signals", {})
    metadata = parsed.get("metadata", {})
    norm = extract_tga_metadata(metadata)
    sample_name = norm.get("sample_name", sample_name)
    result["sample_name"] = sample_name
    result["format"] = fmt

    # 3. Compute
    computed = compute_tga(signals, metadata)
    result["computed"] = computed

    # 4. Generate plot
    plot_png = None
    try:
        plot_png = generate_plot(signals, computed)
    except Exception as e:
        logger.warning(f"Plot generation failed: {e}")

    # 5. Push to elabFTW
    if elab_item_id and elabftw_api_key:
        success, elab_url = push_tga_to_elabftw(
            elab_item_id=elab_item_id,
            sample_name=sample_name,
            signals=signals,
            computed=computed,
            nomad_url=nomad_url,
            plot_png=plot_png,
            elabftw_api_key=elabftw_api_key,
            elabftw_team=elabftw_team,
            upload_id=upload_id,
        )
        if success:
            result["status"] = "completed"
            result["elabftw_url"] = elab_url
        else:
            result["status"] = "push_failed"
    else:
        result["status"] = "completed"  # processed without elabFTW push

    return result


# ── NOMAD Normalizer ─────────────────────────────────────────────────────────


def normalize_tga_entry(entry: Any, archive: Any, logger: Any) -> None:
    """NOMAD normalizer for TgaMeasurement.

    Called when the user toggles ``process_now`` on a TgaMeasurement entry
    (or automatically when a TRIOS JSON result file is detected in the same
    upload). Priority:
      1. If the entry is inside an upload that contains a TRIOS JSON export
         (.json), parse it and fill the result_* fields (measurement output).
      2. Else if ``source_upload_id`` is set, read the raw CSV/TXT file from
         that referenced upload and populate signal + result fields.
      3. Else generate a .tprc from the ELN parameters (no upload).

    If ELABFTW_API_KEY is set, also pushes results to the linked elabFTW item.
    """
    import os
    import requests as _req

    # (1) TRIOS JSON result in the CURRENT upload (auto-detected, no
    #     source_upload_id needed): the entry and the .json live together.
    if _process_trios_json_in_upload(entry, archive, logger):
        return

    upload_id = getattr(entry, "source_upload_id", None)
    if not upload_id:
        # No upload reference -> generate .tprc from the ELN parameters.
        # The elabFTW link / source upload is optional; the procedure file
        # is built purely from the values entered in the form.
        _generate_tprc_from_entry(entry, archive, logger)
        return

    logger.info(f"Processing upload {upload_id} for TGA entry")

    # Fetch upload details from NOMAD
    pat = os.environ.get("NOMAD_PAT", "")
    nomad_url = os.environ.get(
        "NOMAD_API_URL",
        "http://localhost:8000/nomad-oasis/api/v1",
    )
    if not pat:
        logger.warning("NOMAD_PAT not set, cannot read upload")
        return

    try:
        resp = _req.get(
            f"{nomad_url}/uploads/{upload_id}",
            headers={"Authorization": f"Bearer {pat}"},
            timeout=15,
        )
        if resp.status_code != 200:
            logger.warning(f"Cannot fetch upload {upload_id}: {resp.status_code}")
            return
        upload_data = resp.json().get("data", resp.json())
    except Exception as e:
        logger.warning(f"Error fetching upload: {e}")
        return

    upload_name = upload_data.get("upload_name", "unknown.txt")
    server_path = upload_data.get("upload_files_server_path", "")

    # Path translation for container
    if server_path.startswith("/home/debian/nomad-distro-template/.volumes/fs/"):
        server_path = server_path.replace(
            "/home/debian/nomad-distro-template/.volumes/fs/",
            "/app/.volumes/fs/"
        )

    # Find the CSV file in staging
    csv_file = None
    sp = Path(server_path)
    if sp.exists():
        for f in sp.iterdir():
            if f.suffix.lower() in (".csv", ".txt", ".dat"):
                csv_file = f.name
                break
        if not csv_file:
            raw_dir = sp / "raw"
            if raw_dir.exists():
                for f in raw_dir.iterdir():
                    if f.suffix.lower() in (".csv", ".txt", ".dat"):
                        csv_file = f.name
                        break

    if not csv_file:
        logger.warning(f"No CSV found in upload {upload_id}")
        return

    # Read the file
    staging_path = Path(server_path) / csv_file
    raw_path = Path(server_path) / "raw" / csv_file
    if staging_path.exists():
        file_data = staging_path.read_bytes()
    elif raw_path.exists():
        file_data = raw_path.read_bytes()
    else:
        logger.warning(f"File not found: {staging_path}")
        return

    # Write to temp file for parser
    tmp_path = Path(f"/tmp/{upload_id}_{csv_file}")
    tmp_path.write_bytes(file_data)

    try:
        # Detect format and parse
        fmt = detect_format(str(tmp_path))
        if not fmt:
            logger.warning(f"Unknown format: {csv_file}")
            return

        parsed = parse_file(str(tmp_path))
        signals = parsed.get("signals", {})
        metadata = parsed.get("metadata", {})
        sample_name = extract_tga_metadata(metadata).get(
            "sample_name", upload_name
        )

        # Compute
        computed = compute_tga(signals, metadata)

        # Generate plot
        plot_png = generate_plot(signals, computed)

        # ── Populate entry fields ──
        if not entry.results:
            from instrument_data.schema import TgaResults
            entry.results = TgaResults()
        results = entry.results

        # Summary fields
        summary = computed.get("summary", {})
        if summary.get("onset_temperature_c"):
            entry.results.onset_temperature = summary["onset_temperature_c"]
        if summary.get("residue_mass_pct"):
            entry.results.residue_mass_pct = summary["residue_mass_pct"]
        if summary.get("mass_loss_5pct"):
            entry.results.mass_loss_5pct = summary["mass_loss_5pct"]
        if summary.get("mass_loss_10pct"):
            entry.results.mass_loss_10pct = summary["mass_loss_10pct"]
        if summary.get("dtg_max"):
            entry.results.residue_mass_mg = float(abs(summary["dtg_max"]))

        # Mass loss steps
        steps_data = computed.get("steps", [])
        if steps_data:
            from instrument_data.schema import TgaStep
            entry.results.steps = []
            for sd in steps_data:
                step = TgaStep()
                step.peak_dtg_temperature = sd.get("peak_temperature_c")
                step.mass_loss_pct = sd.get("mass_loss_pct")
                step.assignment = sd.get("assignment")
                entry.results.steps.append(step)

        # Signal data
        if "temperature" in signals:
            entry.temperature_signal = signals["temperature"]
        if "weight" in signals or "mass" in signals:
            weight_key = "weight" if "weight" in signals else "mass"
            entry.weight_signal = signals[weight_key]
        if "dta" in signals:
            entry.dta_signal = signals["dta"]

        # Plot as base64
        if plot_png:
            import base64
            entry.summary_plot = base64.b64encode(plot_png).decode("ascii")

        # Source info
        entry.source_file = csv_file
        entry.original_filename = upload_name

        # ── elabFTW push ──
        api_key = os.environ.get("ELABFTW_API_KEY", "")
        team = int(os.environ.get("ELABFTW_TEAM", "29"))
        elab_url = os.environ.get(
            "ELABFTW_API_URL",
            "https://elntest.ub.tum.de/api/v2",
        )

        # Extract elab_item_id from filename
        elab_item_id = None
        m = re.search(r'_item(\d+)', upload_name)
        if m:
            elab_item_id = int(m.group(1))

        if elab_item_id and api_key:
            nomad_gui_url = (
                f"https://researchmcp.duckdns.org/nomad-oasis/"
                f"gui/user/uploads/{upload_id}"
            )
            push_tga_to_elabftw(
                elab_item_id=elab_item_id,
                sample_name=sample_name,
                signals=signals,
                computed=computed,
                nomad_url=nomad_gui_url,
                plot_png=plot_png,
                elabftw_api_key=api_key,
                elabftw_team=team,
                upload_id=upload_id,
            )

        logger.info(f"TGA entry processing complete for {upload_id}")

    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _process_trios_json_in_upload(entry: Any, archive: Any, logger: Any) -> bool:
    """Process a TRIOS JSON export sitting in the SAME upload as the entry.

    The operator app uploads the result .json into the existing upload that
    holds the .tprc and this TgaMeasurement entry (no new entry is created).
    NOMAD re-processes the upload, the normalizer runs, and this function:

      1. finds the .json among the upload's raw files (via archive.m_context),
      2. reads + extracts downsampled signals + metadata (trios_json_reader),
      3. fills the entry's result_* fields, the results (TgaResults) summary
         and the signal arrays used by the PlotSection figures.

    Idempotent: re-processing the same upload just overwrites the same fields
    (no duplicate figures — PlotSection normalize clears self.figures first).

    Returns True if a TRIOS JSON was found and processed (or already done).
    """
    import json as _json

    # Locate the current upload files (staging during processing)
    upload_files = None
    upload_id = None
    try:
        mctx = getattr(archive, "m_context", None)
        upload_id = getattr(mctx, "upload_id", None) or getattr(entry, "source_upload_id", None)
        upload_files = getattr(mctx, "upload_files", None)
    except Exception:
        pass
    if upload_files is None:
        # During a pure normalizer run the upload_files may not be attached;
        # fall back to scanning the upload's server path via source_upload_id.
        if not upload_id:
            return False
        upload_files = None

    # Find the .json / .gz filename
    json_name = None
    try:
        listing = getattr(upload_files, "raw_listdir", None)
        if listing is not None:
            for f in listing():
                path = getattr(f, "path", str(f))
                p = str(path).lower()
                # Skip NOMAD mainfile archives (.archive.json) - they are entry
                # metadata, NOT TRIOS exports. raw_listdir is case-sensitively
                # sorted, so "E2E_....archive.json" can precede the real
                # "<stem>.json" and was picked first (bug 2026-09-08).
                # Issue #5: compressed TRIOS exports are supported too. TRIOS
                # names them "*.gz" (NO ".json" in the filename — verified on
                # a real export: '..._MEASUREMENT_TGA_Kollidon VA64.gz'), so
                # ANY .gz is a candidate; the content is validated below
                # (TRIOS schema URL) before it is treated as a result.
                if p.endswith(".json") or p.endswith(".gz"):
                    if ".archive.json" not in p:
                        json_name = str(path)
                        break
    except Exception:
        json_name = None

    if not json_name:
        return False

    # Read the JSON (STREAMED — never load a 100+ MB export fully into RAM).
    # The worker has a 500 MB memory cap; fo.read()+json.loads() of a 128 MB
    # TRIOS export needs ~600 MB and would OOM-kill the container.
    # Issue #5: .json.gz exports are decompressed on the fly (gzip streams
    # through the same chunked reader, still no full materialization).
    data = None
    is_gz = json_name.lower().endswith(".gz")
    try:
        if upload_files is not None:
            # StagingUploadFiles exposes raw_file(path) as a CONTEXT MANAGER
            # opening the raw file ('br'); raw_file_object(path) only returns
            # a PathObject with exists/size/delete — NO read(). (Verified API
            # on the running instance 2026-09-08.)
            try:
                from instrument_data.trios_json_reader import extract_trios_signals_streaming
                with upload_files.raw_file(json_name) as raw_f:
                    if is_gz:
                        import gzip
                        with gzip.GzipFile(fileobj=raw_f) as gz_f:
                            res = extract_trios_signals_streaming(gz_f, max_points=4000)
                    else:
                        res = extract_trios_signals_streaming(raw_f, max_points=4000)
                sig = res["signals"]
                meta = res["meta"]
                raw = None
                data = None
            except ImportError:
                with upload_files.raw_file(json_name) as raw_f:
                    raw = raw_f.read()
                if is_gz:
                    import gzip
                    raw = gzip.decompress(raw)
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8-sig")
                data = _json.loads(raw)
                res = None
    except Exception as e:
        logger.warning(f"Could not read TRIOS JSON {json_name}: {e}")
        return False

    if res is None and data is None:
        return False

    # Extract signals + metadata (only when the non-streaming path read data;
    # the streaming path already produced res with sig+meta)
    if res is None:
        try:
            from instrument_data.trios_json_reader import extract_trios_signals
            res = extract_trios_signals(data, max_points=4000)
        except Exception as e:
            logger.warning(f"TRIOS JSON parse failed ({json_name}): {e}")
            return False

    meta = res["meta"]
    sig = res["signals"]

    # Fill result_* provenance fields
    try:
        entry.result_json_filename = json_name
        if meta.get("sample_name"):
            entry.result_sample_name = str(meta["sample_name"])
        if meta.get("start_time"):
            entry.result_start_time = str(meta["start_time"])
        if meta.get("operator"):
            entry.result_operator = str(meta["operator"])
        if meta.get("procedure_name"):
            entry.result_procedure_name = str(meta["procedure_name"])
        # crucible (pan) + mass as actually used/weighed by the instrument -
        # TRIOS reports these, the requester only expresses a wish
        if meta.get("pan_type"):
            entry.result_pan_type = str(meta["pan_type"])
        if meta.get("pan_number") not in (None, ""):
            entry.result_pan_number = str(meta["pan_number"])
        if meta.get("sample_mass_mg") is not None:
            entry.result_sample_mass_mg = float(meta["sample_mass_mg"])
        entry.result_row_count = int(meta.get("row_count") or 0)
        entry.result_processed_columns = ",".join(res.get("columns") or [])
    except Exception as e:
        logger.warning(f"Could not set TRIOS JSON provenance: {e}")

    # Signal arrays (downsampled, used by plot)
    try:
        if sig.get("temperature"):
            entry.result_temperature_signal = sig["temperature"]
        if sig.get("time"):
            entry.result_time_signal = sig["time"]
        if sig.get("mass_pct"):
            entry.result_mass_pct_signal = sig["mass_pct"]
        if sig.get("mass_mg"):
            entry.result_mass_mg_signal = sig["mass_mg"]
        if sig.get("dtg"):
            entry.result_dtg_signal = sig["dtg"]
        # The cleaned curve is the one the plots show (and the one the manual
        # workflow produced) - store it next to the raw signal. Window and
        # threshold come from the curve itself; both are stored as well, so the
        # curve can be reproduced and compared with older figures.
        raw_dtg = dtg_for_plot(sig)
        temp_sig = np.asarray(sig.get("temperature") or [], dtype=float)
        span, delta = dtg_clean_parameters(temp_sig, raw_dtg)
        cleaned_dtg, _ = clean_dtg(raw_dtg, span=span, delta=delta)
        if cleaned_dtg is not None:
            entry.result_dtg_cleaned_signal = cleaned_dtg.tolist()
            entry.result_dtg_clean_delta = float(delta)
            if temp_sig.size > 2:
                steps = np.abs(np.diff(temp_sig))
                steps = steps[steps > 0]
                if steps.size:
                    entry.result_dtg_clean_window_c = float(span * np.median(steps))
    except Exception as e:
        logger.warning(f"Could not set TRIOS JSON signals: {e}")

    # Compute TGA results (onset/residue/Td5/Td10/steps) from the JSON signals
    try:
        if sig.get("temperature") and (sig.get("mass_pct") or sig.get("mass_mg")):
            mass_key = "mass_pct" if sig.get("mass_pct") else "mass_mg"
            signals_for_comp = {
                "temperature": sig["temperature"],
                "weight": sig.get("mass_mg") or sig[mass_key],
                "weight_pct": sig.get("mass_pct") or [],
            }
            computed = compute_tga(signals_for_comp, {})
            summary = computed.get("summary", {})
            if not entry.results:
                from instrument_data.schema import TgaResults
                entry.results = TgaResults()
            results = entry.results
            if summary.get("onset_temperature_c"):
                results.onset_temperature = float(summary["onset_temperature_c"])
            if summary.get("residue_mass_pct"):
                results.residue_mass_pct = float(summary["residue_mass_pct"])
            if summary.get("mass_loss_5pct"):
                results.mass_loss_5pct = float(summary["mass_loss_5pct"])
            if summary.get("mass_loss_10pct"):
                results.mass_loss_10pct = float(summary["mass_loss_10pct"])
            if summary.get("dtg_max"):
                results.residue_mass_mg = float(abs(summary["dtg_max"]))
            steps_data = computed.get("steps", [])
            if steps_data:
                from instrument_data.schema import TgaStep
                results.steps = []
                for sd in steps_data:
                    step = TgaStep()
                    step.peak_dtg_temperature = sd.get("peak_temperature_c")
                    step.mass_loss_pct = sd.get("mass_loss_pct")
                    step.assignment = sd.get("assignment")
                    results.steps.append(step)
            logger.info(
                f"TRIOS JSON processed: {json_name} ({meta.get('row_count')} pts, "
                f"downsampled to {len(sig.get('temperature') or [])}), "
                f"residue={summary.get('residue_mass_pct')}%"
            )
            # Der Auftraggeber und die Operatoren erfahren, dass das Ergebnis da
            # ist. Die App wartet selbst, bis das Eintragsarchiv geschrieben ist.
            notify_processing_done(upload_id)
    except Exception as e:
        logger.warning(f"TRIOS JSON compute failed: {e}")
        notify_processing_done(upload_id, str(e))

    return True


def _to_float(value: Any) -> float | None:
    """Convert a value to float, handling pint Quantities (unit-aware).

    For pint quantities the stored unit is preserved (no conversion), so the
    raw magnitude is returned. Use _to_unit() when a specific target unit is
    required (e.g. the TPRC format expects degC and degC/min).
    """
    if value is None:
        return None
    try:
        # pint Quantity -> magnitude (keep stored unit); scalar -> float
        if hasattr(value, "magnitude"):
            return float(value.magnitude)
        return float(value)
    except Exception:
        return None


def _to_unit(value: Any, target_unit: str) -> float | None:
    """Convert a value to a target unit, handling pint Quantities.

    If the value is a pint Quantity, it is converted to ``target_unit``
    (e.g. "delta_degree_Celsius" or "delta_degree_Celsius / minute") and the
    magnitude returned. Scalars pass through unchanged.
    """
    if value is None:
        return None
    try:
        if hasattr(value, "to") and hasattr(value, "magnitude"):
            try:
                return float(value.to(target_unit).magnitude)
            except Exception:
                # conversion failed -> fall back to raw magnitude
                return float(value.magnitude)
        return float(value)
    except Exception:
        return None


def _tprc_sample_name(upload_id: Any, sample_name: Any) -> str:
    """Prefix the short sample id to the name that goes into the .tprc.

    The requester writes this code on the sample they send in; putting it into the
    procedure's sample name makes TRIOS report it back with the measurement
    (Sample.Name -> result_sample_name), so a result can be traced to its
    request automatically. Sample names are not unique, the code is.

    The .tprc's sample-name field holds 66 characters, so code + name fits
    comfortably.
    """
    name = (sample_name or "Sample").strip() or "Sample"
    try:
        from instrument_data.sample_id import sample_id
    except ImportError:
        return name
    code = sample_id(upload_id)
    return f"{code} {name}" if code else name


def _generate_tprc_from_entry(entry: Any, archive: Any, logger: Any) -> None:
    """Build a .tprc procedure file from the TgaMeasurement ELN parameters.

    This is the no-upload path of the normalizer: the user fills in the
    form fields (sample, procedure, temperature program, gas atmosphere)
    and toggles process_now. The .tprc is generated and stored base64-encoded
    on the entry, independent of any NOMAD upload or elabFTW item.
    """
    import base64
    try:
        from tprc_builder import build_tprc
    except ImportError:
        logger.warning("tprc_builder not importable, cannot generate .tprc")
        return
    from instrument_data.schema import (
        RampSegment, IsothermalSegment, MassFlowSegment, BalanceFlowSegment,
    )

    # Map NOMAD enum values to the TRIOS gas names used in the template
    gas_map = {
        "N2": "Nitrogen", "Air": "Air", "Ar": "Argon",
        "Synthetic Air": "Air", "O2": "Oxygen",
    }

    # Pull values from the entry (all optional)
    sample_name = None
    operator_name = None
    if getattr(entry, "sample", None) is not None:
        sample_name = getattr(entry.sample, "sample_name", None)
        operator_name = getattr(entry.sample, "operator", None)
    procedure_name = getattr(entry, "procedure_name", None)
    gas = getattr(entry, "gas_atmosphere", None)
    # DIT-297: the pan type is part of the procedure, not a display field.
    # Platinum HT is the lab's standard pan on the TGA550; an explicit
    # crucible on the entry (e.g. Alumina for a metallic sample) wins.
    crucible_type = getattr(entry, "crucible_type", None) or "Platinum HT"

    # The upload this .tprc is generated for. The TgaMeasurement entry lives in
    # the upload that the request created, so this is the same id the requester
    # was given as sample code and that NOMAD and the operator app display.
    mctx = getattr(archive, "m_context", None)
    upload_id = (getattr(mctx, "upload_id", None)
                 or getattr(entry, "source_upload_id", None))

    # Temperature program: build the full ordered segment list (not just
    # one representative rate/temperature) so every segment the user entered
    # ends up in the generated .tprc.
    raw_segments = getattr(entry, "temperature_segments", None) or []
    segment_dicts = []
    for seg in raw_segments:
        if seg is None:
            continue
        # Which concrete type a segment is - and therefore which fields it
        # has and what it means - is now decided by which class it's an
        # instance of (chosen by the user in the ELN's type-selection
        # dropdown), not by a separate "segment_type" string field.
        if isinstance(seg, RampSegment):
            segment_dicts.append({
                "type": "ramp",
                # TPRC stores absolute temperatures in degC. NOMAD stores
                # degC quantities as absolute degree_Celsius, so convert to
                # that unit (100 K -> -173.15 degC, 400 degC -> 400.0).
                "end_temp": _to_unit(getattr(seg, "end_temp", None), "degree_Celsius"),
                "rate": _to_unit(getattr(seg, "rate", None), "delta_degree_Celsius / minute"),
            })
        elif isinstance(seg, IsothermalSegment):
            segment_dicts.append({
                "type": "isothermal",
                "duration_min": _to_unit(getattr(seg, "duration_min", None), "minute"),
            })
        elif isinstance(seg, MassFlowSegment):
            segment_dicts.append({
                "type": "mass_flow",
                "flow_rate": _to_unit(getattr(seg, "flow_rate", None), "mL / minute"),
            })
        elif isinstance(seg, BalanceFlowSegment):
            segment_dicts.append({
                "type": "balance_flow",
                "flow_rate": _to_unit(getattr(seg, "flow_rate", None), "mL / minute"),
            })
        else:
            # A list item was added but never given a concrete type (e.g.
            # the user clicked "+" but never picked Ramp/Isothermal/Mass
            # Flow/Balance Flow from the type-selection dropdown). Record it
            # with an unrecognized "type" instead of silently dropping it -
            # tprc_builder's existing validation already rejects unknown
            # types with a clear message, so this reuses that path rather
            # than adding a second, separate error-reporting mechanism.
            segment_dicts.append({"type": "(no type selected)"})

    if not segment_dicts:
        logger.warning(
            "No temperature_segments set - nothing to generate. "
            "Fill in at least one temperature program segment or link an upload."
        )
        entry.procedure_status = "Missing: no temperature segments entered"
        return

    # The pan (slot) number the operators assigned. It goes in front of the
    # procedure title and of the .tprc file name, because the operator works on
    # a numbered pan and both are how the sample is found again in TRIOS.
    pan_number = getattr(entry, "pan_number", None)
    if pan_number in ("", None):
        pan_number = None

    params = {
        "sample_name": _tprc_sample_name(upload_id, sample_name),
        "procedure_name": procedure_name or "TGA procedure",
        "gas_atmosphere": gas_map.get(gas, gas) if gas else "Nitrogen",
        "crucible_type": crucible_type,
    }
    if operator_name:
        params["operator_name"] = str(operator_name)
    # Die Purge-Fluesse kommen NICHT hier hinein. Es gibt genau einen Ort
    # dafuer: die Settings der Bediener-App. Sie setzt das MassFlow/BalanceFlow-
    # Paar beim Export in den TRIOS-Ordner ein (tprc_builder.apply_flows) - fuer
    # die Einzel-.tprc und den Batch gleich. Damit kann ein Antrag die
    # Labor-Einstellung nicht ueberschreiben, und es gibt keine zweite Wahrheit.
    if pan_number is not None:
        # tprc_builder prefixes the title itself (with_slot); the processor only
        # passes the number so the same rule lives in one place.
        params["slot"] = pan_number
    logger.info(
        "Generating .tprc from ELN parameters: %s, %d segment(s)"
        % (params, len(segment_dicts))
    )

    # Derive the procedure description from the structured segments, so the
    # data entered in the form also lands in the derived fields.
    if not getattr(entry, "procedure_segments", None):
        desc_parts = []
        for sd in segment_dicts:
            sd_type = sd["type"]
            if sd_type == "isothermal":
                dur = sd.get("duration_min")
                hold = " for %s min" % dur if dur is not None else ""
                desc_parts.append("Isothermal%s" % hold)
            elif sd_type == "ramp":
                rate = sd.get("rate")
                end = sd.get("end_temp")
                if rate is not None and end is not None:
                    desc_parts.append("%s K/min to %s C" % (rate, end))
                elif end is not None:
                    desc_parts.append("to %s C" % end)
            elif sd_type == "mass_flow":
                desc_parts.append("Mass Flow %s mL/min" % sd.get("flow_rate"))
            elif sd_type == "balance_flow":
                desc_parts.append("Balance Flow %s mL/min" % sd.get("flow_rate"))
        if desc_parts:
            try:
                entry.procedure_segments = "; ".join(desc_parts)
            except Exception:
                pass

    try:
        tprc_bytes = build_tprc(params, segment_dicts, logger=logger)
    except ValueError as e:
        logger.warning("Cannot generate .tprc, fix the temperature segments: %s" % e)
        entry.procedure_status = "Missing: %s" % e
        return
    except Exception as e:
        logger.warning("build_tprc failed: %s" % e)
        entry.procedure_status = "Error: %s" % e
        return

    safe_sample = "".join(c for c in (sample_name or "Sample") if c.isalnum() or c in "-_ ").strip() or "Sample"
    # Pan number FIRST in the file name: the operator sorts the .tprc files in
    # the TRIOS method folder by pan, so "03_Sample.tprc" is found by number.
    # Without a pan number the name stays as before (no leading underscore).
    if pan_number is not None:
        try:
            pan_label = "%02d" % int(str(pan_number).strip())
        except (TypeError, ValueError):
            pan_label = str(pan_number).strip()   # non-numeric pan label ('A1')
        entry.tprc_filename = "%s_%s.tprc" % (pan_label, safe_sample)
    else:
        entry.tprc_filename = "%s.tprc" % safe_sample

    # Store base64 copy on the entry (visible in the ELN form)
    entry.generated_tprc = base64.b64encode(tprc_bytes).decode("ascii")

    # Also add the .tprc as a real file under "Upload Files"
    added = False
    try:
        upload_files = archive.m_context.upload_files
        if upload_files is not None and hasattr(upload_files, "add_rawfiles") and not upload_files.is_frozen:
            tmp_path = None
            try:
                import tempfile, os, shutil
                # Use the target filename so add_rawfiles keeps the correct name
                tmp_dir = tempfile.mkdtemp(prefix="tprc_gen_")
                tmp_path = os.path.join(tmp_dir, entry.tprc_filename)
                with open(tmp_path, "wb") as tf:
                    tf.write(tprc_bytes)
                upload_files.add_rawfiles(tmp_path, target_dir="")
                added = True
            finally:
                if tmp_path is not None:
                    try:
                        shutil.rmtree(os.path.dirname(tmp_path), ignore_errors=True)
                    except Exception:
                        pass
    except Exception as e:
        logger.warning("Could not add .tprc to upload files: %s" % e)

    logger.info(
        "Generated .tprc (%d bytes) -> %s (upload_files=%s)"
        % (len(tprc_bytes), entry.tprc_filename, added)
    )

    entry.procedure_status = "Ready" if added else "Ready (could not attach file to upload, check log)"

    _add_operator_group(archive, logger)


def _add_operator_group(archive: Any, logger: Any) -> None:
    """Add the tga-operators group as coauthor on this upload, so operator
    accounts (non-admin PATs) that are members of that group see it in
    their own upload list. NOMAD's admin flag is ignored by the uploads
    list endpoint - only per-upload coauthor/coauthor_group membership
    makes an upload appear there (confirmed against
    nomad/app/v1/routers/uploads.py: get_role_query, on the live server).
    """
    import os
    import requests as _req

    upload_id = getattr(archive.m_context, "upload_id", None)
    if not upload_id:
        return

    pat = os.environ.get("NOMAD_PAT", "")
    nomad_url = os.environ.get(
        "NOMAD_API_URL", "http://localhost:8000/nomad-oasis/api/v1"
    )
    if not pat:
        logger.warning("NOMAD_PAT not set, cannot share upload with tga-operators")
        return

    group_id = "tga-operators-6a7ae5e4cec5e87bf39df8a3"
    headers = {"Authorization": f"Bearer {pat}"}
    try:
        get_resp = _req.get(f"{nomad_url}/uploads/{upload_id}", headers=headers, timeout=15)
        if get_resp.status_code != 200:
            logger.warning(
                "Could not read upload %s to share with tga-operators: HTTP %d"
                % (upload_id, get_resp.status_code)
            )
            return
        current = (get_resp.json().get("data", {}) or {}).get("coauthor_groups") or []
        if group_id in current:
            return
        resp = _req.post(
            f"{nomad_url}/uploads/{upload_id}/edit",
            json={"metadata": {"coauthor_groups": current + [group_id]}},
            headers=headers,
            timeout=15,
        )
        if resp.status_code in (200, 201):
            logger.info("Shared upload %s with tga-operators" % upload_id)
        else:
            logger.warning(
                "Could not share upload %s with tga-operators: HTTP %d %s"
                % (upload_id, resp.status_code, resp.text[:200])
            )
    except Exception as e:
        logger.warning("Error sharing upload %s with tga-operators: %s" % (upload_id, e))
