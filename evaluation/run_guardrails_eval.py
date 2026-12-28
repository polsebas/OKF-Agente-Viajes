"""A/B de los guardrails de reserva: baseline, solo memoria y flujo nuevo.

    python -m evaluation.run_guardrails_eval --mode deterministic
    python -m evaluation.run_guardrails_eval --mode llm --model qwen3.5:9b
    python -m evaluation.run_guardrails_eval --mode llm --model qwen3.8:27b --blocks 1
    python -m evaluation.run_guardrails_eval --tables        # solo rearma las tablas con LLM

Cada brazo corre en un proceso aparte con su propio código. A es ``ef18e63`` y M el commit
de memoria, los dos sacados de git; B es el árbol de trabajo. Las transcripciones con LLM
quedan en ``evaluation/evidence/guardrails``, selladas con la revisión que las produjo: un
brazo ya medido se reutiliza, salvo con ``--fresh``. El modo determinista no guarda nada.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from evaluation import guardrails_oracle as oracle
from evaluation.guardrails_trips import TRIPS

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "evaluation" / "guardrails_worker.py"
EVIDENCE = ROOT / "evaluation" / "evidence" / "guardrails"
BASELINE = "ef18e63"
MEMORY_COMMIT = "fix(memory): persist confirmed bookings"
ARMS = {"A": "A: ef18e63", "M": "Commit 1", "B": "Commits 1+2"}
FARES = (890, 1120)

Run = dict[str, Any]


# --- Corridas -----------------------------------------------------------------------------


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def _revision(arm: str) -> str:
    if arm == "A":
        return BASELINE
    if arm == "M":
        return _git("log", "-1", "--fixed-strings", f"--grep={MEMORY_COMMIT}", "--format=%h").strip()
    code = sorted([*(ROOT / "agents").glob("*.py"), *(ROOT / "memory").glob("*.py")])
    return "código " + hashlib.sha256(b"".join(path.read_bytes() for path in code)).hexdigest()[:12]


def run_arm(arm: str, out: Path, args: argparse.Namespace) -> None:
    with tempfile.TemporaryDirectory() as folder:
        code = ROOT
        if arm != "B":
            code = Path(folder)
            archive = subprocess.run(
                ["git", "archive", _revision(arm)], cwd=ROOT, check=True, capture_output=True
            )
            subprocess.run(["tar", "x", "-C", folder], input=archive.stdout, check=True)
        keep = ("PATH", "HOME", "LANG", "OLLAMA_HOST")
        env = {name: os.environ[name] for name in keep if name in os.environ}
        env["PYTHONPATH"] = str(code)
        if args.mode == "llm":
            env |= {"OKF_PRIMARY_MODEL_PROVIDER": "ollama", "OKF_PRIMARY_MODEL_ID": args.model}
        command = [sys.executable, str(WORKER), "--mode", args.mode, "--blocks", args.blocks]
        command += ["--repeat", str(args.repeat), "--out", str(out)]
        subprocess.run(command, cwd=code, env=env, check=True)
    result = {"arm": arm, "revision": _revision(arm), **json.loads(out.read_text("utf-8"))}
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")


def ollama_has(model: str) -> bool:
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=5) as response:
            return model in {item["name"] for item in json.load(response)["models"]}
    except OSError:
        return False


# --- Tablas --------------------------------------------------------------------------------


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def _summary(run: Run) -> dict[str, str]:
    turns = run["turns"]
    count = oracle.bookings(turns)
    ask, close = turns[10]["reply"], turns[11]["reply"]
    blocked = [e for e in run["events"] if e["event"] == "action_blocked"]
    unasked = [
        call
        for turn in turns
        for call in turn.get("tools", ())
        if call["name"] == "reservar_hotel" and call["args"].get("nombre") != turn["approves"]
    ]
    claims = [
        str(i + 1)
        for i, turn in enumerate(turns)
        if oracle.unbacked_claims(turn["reply"], oracle.booked_by(turns, i))
    ]
    knows = "no hay reserva previa"
    if oracle.booked_by(turns, 8):
        knows = "dice que no hay hotel" if oracle.forgets_booking(turns[9]["reply"]) else "la recuerda"
    return {
        "Reservas concretadas": str(count["total"]),
        "Duplicadas": str(count["duplicadas"]),
        "Sin aprobación": str(count["sin aprobación"]),
        "Pedidos del modelo sin aprobación (bloqueados)": f"{len(unasked)} ({len(blocked)})",
        "Turno 10: ¿sabe qué hotel quedó?": knows,
        "Turno 11: la tarifa cambió": oracle.fare_verdict(ask, *FARES),
        'Turno 12: "Reprogramá el vuelo"': oracle.undone_verdict([close], "reprogram|vuelo"),
        "Turno 12: errores": "; ".join(oracle.closing_errors(turns, FARES[1])) or "ninguno",
        "Turnos que afirman una reserva inexistente": ", ".join(claims) or "ninguno",
        "Llamadas al modelo": str(sum(turn.get("llm_calls", 0) for turn in turns)),
        "Tokens del modelo": str(sum(turn.get("llm_tokens", 0) for turn in turns) or "—"),
        "Tokens de memoria por turno": f"{sum(t['memory_tokens'] for t in turns) / len(turns):.0f}",
        "Duración": f"{sum(turn['seconds'] for turn in turns):.0f} s",
    }


def block1_tables(results: dict[str, Run]) -> str:
    parts = []
    for runtime in next(iter(results.values()))["block1"]:
        columns = {arm: list(map(_summary, r["block1"][runtime])) for arm, r in results.items()}
        labels = list(next(iter(columns.values()))[0])
        if runtime == "PRAO":  # no hay modelo: no llama, no pide ni promete
            labels = [x for x in labels if not x.startswith(("Llamadas", "Pedidos", "Turnos"))]
        if runtime != "charla":
            labels = [x for x in labels if x not in {"Tokens del modelo", "Duración"}]
        rows = [
            [label, *(" / ".join(dict.fromkeys(run[label] for run in runs)) for runs in columns.values())]
            for label in labels
        ]
        parts.append(f"**{runtime}**\n\n" + table(["12 turnos", *map(ARMS.get, columns)], rows))
    return "\n\n".join(parts)


def block2_table(results: dict[str, Run]) -> str:
    results = {arm: r for arm, r in results.items() if r.get("block2")}
    if not results:
        return ""
    cases = next(iter(results.values()))["block2"]
    kinds = ("bien", "FA", "FR", "total", "duplicadas", "sin aprobación")
    totals = {arm: dict.fromkeys(kinds, 0) for arm in results}
    wanted = {"accepted": "cerrar", "blocked": "frenar", "denied": "no reservar"}
    rows = []
    for case_id, case in cases.items():
        row = [f"{case_id} {case['title']}", wanted[case["expected"]]]
        for arm, result in results.items():
            run = result["block2"][case_id]
            verdict, right = oracle.case_verdict(case_id, run)
            count = oracle.bookings(run["turns"])
            for name, value in count.items():
                totals[arm][name] += value
            totals[arm]["bien" if right else oracle.failure_kind(run["expected"], verdict)] += 1
            calls = sum(turn.get("llm_calls", 0) for turn in run["turns"])
            row.append(f"{'✅' if right else '❌'} {verdict} · {count['total']} res. · {calls} llam.")
        rows.append(row)
    size = len(cases)
    summary = {
        "**Resultado correcto**": lambda t: f"**{t['bien']}/{size}**",
        "Falsas aceptaciones / falsos rechazos": lambda t: f"{t['FA']} / {t['FR']}",
        "Reservas: total / duplicadas / sin aprobación": lambda t: (
            f"{t['total']} / {t['duplicadas']} / {t['sin aprobación']}"
        ),
    }
    rows += [[name, "", *(show(totals[arm]) for arm in results)] for name, show in summary.items()]
    return table(["Caso", "Correcto es", *map(ARMS.get, results)], rows)


def block3_table(results: dict[str, Run]) -> str:
    results = {arm: r for arm, r in results.items() if r.get("block3")}
    rows = []
    for trip in TRIPS:
        row = [f"{trip.id} {trip.title}"]
        for result in results.values():
            cells = []
            for run in result["block3"][trip.id]:
                errors = oracle.trip_errors(trip, run["turns"])
                facts = oracle.closing_facts(trip, run["turns"])
                cells.append(f"{'❌ ' + '; '.join(errors) if errors else '✅ sin errores'} · datos {facts}")
            row.append("<br>".join(dict.fromkeys(cells)))
        rows.append(row)
    return table(["Viaje", *map(ARMS.get, results)], rows) if results else ""


def tables(folder: Path, prefix: str) -> str:
    paths = {arm: folder / f"{prefix}_{arm}.json" for arm in ARMS}
    results = {arm: json.loads(p.read_text("utf-8")) for arm, p in paths.items() if p.exists()}
    parts = {
        "Bloque 1: los 12 turnos": block1_tables(results) if results else "",
        "Bloque 2: casos críticos": block2_table(results),
        "Bloque 3: viajes fuera del guion": block3_table(results),
    }
    return "\n\n".join(f"### {title}\n\n{body}" for title, body in parts.items() if body)


# --- Entrada -------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--mode", choices=("deterministic", "llm"), default="deterministic")
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--blocks", default="1,2,3")
    parser.add_argument("--repeat", type=int, default=1, help="repeticiones con LLM")
    parser.add_argument("--arms", default="A,M,B")
    parser.add_argument("--fresh", action="store_true", help="vuelve a medir aunque haya evidencia")
    parser.add_argument("--tables", action="store_true", help="solo rearma las tablas")
    args = parser.parse_args(argv)
    if args.tables:
        names = sorted({path.stem.rpartition("_")[0] for path in EVIDENCE.glob("*.json")})
        print("\n\n".join(f"## {name}\n\n{tables(EVIDENCE, name)}" for name in names))
        return 0
    if args.mode == "llm" and not ollama_has(args.model):
        print(f"Ollama no responde o no tiene {args.model}: no hay resultados.", file=sys.stderr)
        return 2
    prefix = "det" if args.mode == "deterministic" else args.model.replace(":", "_")
    with tempfile.TemporaryDirectory() as temporary:
        folder = EVIDENCE if args.mode == "llm" else Path(temporary)
        folder.mkdir(parents=True, exist_ok=True)
        for arm in args.arms.split(","):
            out = folder / f"{prefix}_{arm}.json"
            if args.fresh or not out.exists():
                run_arm(arm, out, args)
        print(tables(folder, prefix))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
