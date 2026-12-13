"""Rebuild versioned tables and the claim audit from preserved local observations."""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re

from .isolated import dump, read, sha

CLAIM_FIELDS = ("claim_id", "source_section", "reviewer_id", "claimed_value", "observed_value",
                "denominator", "status", "evidence_path", "explanation")

TABLES = (
    "baseline", "ar_by_test", "ast_adherence", "case_mapping", "historical_mutation",
    "failure_scenarios", "failure_runs", "report_fields", "message_inventory", "message_quality",
    "message_contrasts", "visibility_summary", "report_pairs",
    "mutation_panel", "mutation_verdicts", "mutation_summary", "mutation_transitions", "mutation_exclusions",
    "mutation_transition_matrix", "survivors", "contract_cases", "coverage", "survivor_extension_summary",
    "slugify_differential", "detector_cases", "assertion_trace", "detector_disagreements", "detector_cross",
    "external_corpus", "external_candidates", "external_runs", "external_summary", "external_runtime_summary",
    "report_condition_pairs",
)
COMMON = ("row_id", "run_id", "experiment_id", "corpus_id", "source_commit", "evidence_path",
          "evidence_sha256", "function", "condition", "status")
EMPTY_COLUMNS = {"mutation_exclusions": ("proposal_id", "mutant_id", "exclusion", "diff_path"),
                 "slugify_differential": ("mutant_id", "alphabet", "denominator", "differences")}


def scalar(value):
    if isinstance(value, (list, tuple, dict, bool)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def csv_file(path, rows, headers):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys([*headers, *(k for row in rows for k in row)]))
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows({k: scalar(v) for k, v in row.items()} for row in rows)


def reconcile(rows, output):
    for table, items in rows.items():
        if len({r["row_id"] for r in items}) != len(items):
            raise ValueError(f"duplicate row ID in {table}")
        for r in items:
            path = r["evidence_path"]
            if not path:
                continue
            evidence = output / path
            if not evidence.exists():
                evidence = Path(path)
            if evidence.is_file() and sha(evidence.read_bytes()) != r["evidence_sha256"]:
                raise ValueError(f"evidence digest mismatch at {path}")
            if not evidence.is_file() and not path.startswith("artifacts/pilot_codex_run/"):
                raise FileNotFoundError(path)
    ids = [r["proposal_id"] for r in rows["mutation_panel"]]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate proposal identities")
    panel = {r["mutant_id"] for r in rows["mutation_panel"] if not r["exclusion"]}
    verdicts = {(r["condition"], r["mutant_id"]) for r in rows["mutation_verdicts"]}
    if verdicts != {(cond, mid) for cond in ("v0", "control", "D", "DS") for mid in panel}:
        raise ValueError("incompatible effective panel or missing verdict")
    for row in rows["mutation_summary"]:
        assert row["panel"] == row["killed"] + row["survived"] + row["indeterminate"]
        assert row["offered"] == row["panel"] + row["no_op"] + row["duplicate"] + row["invalid"]
    for row in rows["baseline"]:
        assert row["collected"] == sum(row[k] for k in ("passed", "failed", "skipped", "xfail", "xpass"))


def read_historical(rows, output):
    historical = defaultdict(Counter)
    for r in rows["historical_mutation"]:
        path = Path(r["evidence_path"])
        key = r["condition"]
        for field in ("killed", "survived", "panel_size"):
            historical[key][field] += r[field]
        if path.is_file():
            raw = dict(re.findall(r"(?m)^\s*(examples\.\S+): (killed|survived)\s*$", path.read_text()))
            historical[key]["logs_verified"] += (
                sum(raw.get(k) == "killed" for k in r["ids"]) == r["killed"] and
                sum(raw.get(k) == "survived" for k in r["ids"]) == r["survived"])
    # Persist the audit of historical text logs for standalone rebuilds.
    path = output / "historical_log_audit.json"
    if path.exists() and not any(value["logs_verified"] for value in historical.values()):
        return read(path)
    dump(path, historical)
    return historical


def summarize(rows, output):
    baseline = {}
    for c in ("v0", "control", "D", "DS"):
        cohort = [r for r in rows["baseline"] if r["condition"] == c]
        if cohort:
            baseline[c] = {k: sum(r[k] for r in cohort)
                           for k in ("definitions", "asserts", "unlabeled", "alerts", "passed", "no_ast_assert")}
    processes = Counter(p.parts[-4] for p in output.glob("**/raw/*/*/*/process.json"))
    provenance_path = output / "provenance.json"
    generation = read(provenance_path)["generations"] if provenance_path.exists() else []
    primary = [r for r in rows["mutation_summary"] if r["function"] == "all"]
    controlled = [f for f in rows["failure_runs"] if f["mode"] == "auto" and f["scenario_id"] > "F04"]
    contrasts = [r for r in rows["message_contrasts"] if r["classification"] == "new_replication"]
    incorrect = [r for r in rows["message_contrasts"] if r["classification"] == "synthetic_control"]
    state = {}
    for key in ("E0", "E1", "E2", "E3", "E4", "E5"):
        state[key] = "complete" if (output / "raw" / "derived" / f"{key}.json").exists() else "blocked"
    if generation and any(not r["reported_model"] or not r["historical_cli_version"] for r in generation):
        state["E0"] = "partial"
    if rows["external_summary"] and any(r["status"] != "passed" for r in rows["external_summary"]):
        state["E5"] = "partial"
    return {
        "phase_status": state,
        "processes_by_phase": dict(sorted(processes.items())),
        "E0": {"baseline_totals": baseline, "total_passed": sum(r["passed"] for r in baseline.values()),
               "v0_by_function": [[r["definitions"], r["passed"]] for r in rows["baseline"] if r["condition"] == "v0"],
               "requested_configuration": sorted({(r["requested_model"], r["requested_effort"], r["requested_timeout_s"])
                                                  for r in generation}),
               "prompts": len(generation), "parent_matches": sum(r["v0_prompt_exact"] is True for r in generation),
               "revisions": sum(r["condition"] != "v0" for r in generation),
               "prompt_hashes_match": sum(r["prompt_hash_match"] for r in generation),
               "raw_responses_matching_events": sum(r["raw_response_matches_event"] for r in generation),
               "observed_tool_events": sum(r["observed_tool_events"] for r in generation),
               "adherent": sum(r["status"] == "adherent" for r in rows["ast_adherence"]),
               "effective": sum(r["effective"] for r in rows["ast_adherence"]),
               "control_mapping": dict(Counter(r["status"] for r in rows["case_mapping"])),
               "v0_zero_assert_raises": sum(r["condition"] == "v0" and not r["asserts"]
                                            and r["uses_pytest_raises"] for r in rows["ar_by_test"]),
               "historical_mutation": read_historical(rows, output)},
        "E1": {"historical_insertions": len(rows["message_inventory"]),
               "historical_distinct_texts": len({r["text"] for r in rows["message_inventory"]}),
               "historical_affected_functions": sorted({r["function"] for r in rows["message_inventory"]}),
               "historical_texts": sorted({r["text"] for r in rows["message_inventory"]}),
               "scenarios": len(rows["failure_scenarios"]),
               "visibility": rows["visibility_summary"], "controlled_additional_auto": len(controlled),
               "controlled_additional_failed": sum(r["status"] == "failed" for r in controlled),
               "controlled_additional_passed": sum(r["status"] == "passed" for r in controlled),
               "contrasts": len(contrasts), "contrasts_adding_input": sum("input_visible" in r["new_fields"] for r in contrasts),
               "incorrect_controls": len(incorrect),
               "incorrect_emitted": sum(r["visibility"] == "emitted" for r in incorrect),
               "v0_auto_only_input_and_expected": sum(
                   r["condition"] == "v0" and {"input_visible", "expected_value_visible"}.issubset(r["auto_only_fields"])
                   for r in rows["report_pairs"]),
               "v0_auto_only_fields": dict(Counter(f for r in rows["report_pairs"]
                   if r["condition"] == "v0" for f in r["auto_only_fields"]))},
        "E2": {"overall": primary, "per_function": rows["mutation_summary"],
               "n_transitions": len(rows["mutation_transitions"]),
               "divergences": sum(r["different"] for r in rows["mutation_transitions"])},
        "E3": {"survivors": len(rows["survivors"]),
               "classifications": dict(Counter(r["status"] for r in rows["survivors"])),
               "safe_divide": rows["survivor_extension_summary"], "coverage": rows["coverage"],
               "slugify": rows["slugify_differential"]},
        "E4": {"definitions": len({r["test_id"] for r in rows["detector_cases"]}),
               "cases": len(rows["detector_cases"]),
               "cross": rows["detector_cross"], "disagreements": dict(Counter(r["disagreement"]
                   for r in rows["detector_disagreements"]))},
        "E5": rows["external_summary"],
        "E5_runtime": rows["external_runtime_summary"],
    }


def claim_audit(s, manifest):
    rows = []

    def append(key, section, reviewer, claim, observed, n, evidence, explanation="", status=None):
        if status is None:
            status = "blocked" if observed is None else "confirmed" if claim == observed else "different"
        rows.append(dict(zip(CLAIM_FIELDS, (key, section, reviewer, claim, observed, n, status,
                                           evidence, explanation), strict=True)))

    a, b, m, sv, d = [s[f"E{i}"] for i in range(5)]
    for condition, claim in zip(("v0", "control", "D", "DS"),
                                ([24,14,14,2,101], [19,12,12,2,101], [24,14,12,0,101], [24,14,10,0,101])):
        observed = a["baseline_totals"].get(condition)
        append(f"baseline_{condition}", "IV.A Tabla I", "B1/B5/B6", claim,
               list(observed.values())[:5] if observed else None, "8 suites",
               "tables/baseline.csv")
    append("baseline_total", "IV.A", "B1", 404, a["total_passed"], "32 suites", "tables/baseline.csv")
    append("v0_raises_without_assert", "IV.A", "B3", 12, a["v0_zero_assert_raises"], "24 definitions", "tables/ar_by_test.csv")
    append("baseline_v0_per_function", "Revisión §7 Tabla I", "B5",
           [[3,11],[4,17],[3,14],[3,11],[2,8],[3,15],[2,13],[4,12]], a["v0_by_function"], "8 funciones",
           "tables/baseline.csv")
    append("rendered_prompts", "III.B", "B4", 32, a["prompts"], 32, "provenance.json")
    append("reviews_with_exact_v0", "III.B", "B4", 24, a["parent_matches"], a["revisions"], "provenance.json")
    append("requested_agent", "III.C", "B4", ["gpt-6.2-sol","low",180], list(a["requested_configuration"][0])
           if len(a["requested_configuration"]) == 1 else a["requested_configuration"], "32 prompts",
           "provenance.json", "La configuración se verifica en el manifiesto; el modelo efectivo y la versión CLI carecen de identificador", "partially_verified")
    append("historical_events_and_raw_response_missing", "III.C", "B4", "missing", a["raw_responses_matching_events"],
           a["prompts"], "provenance.json", "Se recuperaron eventos y respuestas coincidentes; cero eventos de herramientas observados")
    append("adherence", "IV.A", "B1/B4", 16, a["adherent"], 16, "tables/ast_adherence.csv")
    append("modified_files", "IV.A", "B1", 4, a["effective"], 16, "tables/ast_adherence.csv")
    append("affected_tests", "IV.A", "B1", ["median","safe_divide"], b["historical_affected_functions"],
           "2 tests", "tables/message_inventory.csv")
    append("control_matching", "IV.A", "B6", 101, a["control_mapping"].get("matched"),
           sum(a["control_mapping"].values()), "tables/case_mapping.csv")
    append("historical_insertions", "IV.B Tabla II", "B8", 6, b["historical_insertions"], "16 D/DS", "tables/message_inventory.csv")
    append("historical_texts", "IV.B Tabla II", "B8", 4, b["historical_distinct_texts"], "6 insertions", "tables/message_inventory.csv")
    append("scenario_count", "IV.B", "B1/B3", 17, b["scenarios"], "per condition/mode", "tables/failure_scenarios.csv",
           "Diseño nuevo; el panel exacto no está en el suplemento local", "partially_verified")
    append("additional_failures", "IV.B", "B3", [36,3],
           [b["controlled_additional_failed"],b["controlled_additional_passed"]],
           b["controlled_additional_auto"], "tables/failure_runs.csv", "Réplica nueva, modo auto", "partially_verified")
    historical_texts = sorted([
        "median should return a float", "median should approximately equal the expected value",
        "Expected safe_divide to return a float", "Expected the result to equal the expected quotient",
    ])
    append("historical_message_text_exact", "IV.B Tabla II", "B8", historical_texts, b["historical_texts"],
           "4 texts", "tables/message_inventory.csv")
    for condition, value in (("v0",[0,0,17]),("D",[2,8,7]),("DS",[10,0,7])):
        report = next((r for r in b["visibility"] if r["condition"] == condition
                       and r["mode"] == "auto" and r["scope"] == "all"), None)
        append("visibility_"+condition, "IV.B Fig. 2", "B3/B8", value,
               [report[k] for k in ("emitted","source_only","not_shown")] if report else None,
               report["denominator"] if report else None, "tables/visibility_summary.csv",
               "Orden emisión, código, ausente. Réplica con escenarios definidos localmente")
    append("additional_processes", "IV.B", "B3", 124,
           sum(n for k,n in s["processes_by_phase"].items() if k in ("E1","E1b","E3","E4","E5","E5x")),
           "procesos de extensiones", "summary.json",
           "Excluye E0, E2 y el control de aislamiento. Paneles y diseño de procesos difieren")
    append("auto_extra_parameters", "IV.B", "B3", 4, b["v0_auto_only_input_and_expected"],
           b["scenarios"], "tables/report_pairs.csv", "Pares v0 con ambos campos exclusivos de auto.")
    append("deterministic_contrasts", "IV.B", "B8", [16,0],
           [b["contrasts"],b["contrasts_adding_input"]], b["contrasts"],
           "tables/message_contrasts.csv", "Número de variantes y variantes que añaden campo entrada al auto")
    append("wrong_message_controls", "IV.B", "B8", 5,b["incorrect_controls"],b["incorrect_controls"],
           "tables/message_contrasts.csv","Los controles son materiales nuevos.")
    for c in ("control","D","DS"):
        h = a["historical_mutation"].get(c)
        append("historical_killed_"+c, "IV.C", "B2", [93,98],
               [h["killed"],h["panel_size"]] if h else None, 8,
               "historical_log_audit.json", f"Registros de resultado coincidentes en {h['logs_verified']}/8 funciones" if h else "")
    append("historical_v0", "III.C", "B2", "missing", "missing", "8 functions", "tables/historical_mutation.csv")
    append("exact_previous_panel", "III.C", "B2", "100 propuestas con fuentes", None, 100,
           "tables/mutation_panel.csv", "El suplemento del panel complementario previo no está disponible", "not_reproducible")
    for row in m["overall"]:
        cond = row["condition"]
        append("new_killed_"+cond, "IV.C", "B2", [93,98], [row["killed"],row["denominator"]],
               row["panel"], "tables/mutation_summary.csv", "Panel generado de forma independiente")
        append("new_raw_"+cond, "III.C/IV.C", "B2", [93,100,2],
               [row["killed"],row["raw_denominator"],row["no_op"]], row["offered"], "tables/mutation_summary.csv")
        append("new_micro_percent_"+cond, "IV.C", "B2", 94.90,
               round(row["ms_panel_percent"],2) if row["ms_panel_percent"] is not None else None,
               row["denominator"],"tables/mutation_summary.csv")
        append("new_macro_"+cond, "IV.C", "B2", 90.77,
               round(row["macro_percent"],2) if row["macro_percent"] is not None else None,
               row["valid_macro_functions"],"tables/mutation_summary.csv")
        six = sum(r["function"]!="all" and r["condition"]==cond and r["ms_panel_percent"]==100
                  for r in m["per_function"])
        append("new_full_scores_"+cond,"IV.C Fig. 4","B5",6,six,8,"tables/mutation_summary.csv")
    append("new_divergences", "IV.C", "B2",0,m["divergences"],m["n_transitions"],"tables/mutation_transitions.csv")
    for fun, claim in (("safe_divide",[2,6]),("slugify",[13,14])):
        r = next((r for r in m["per_function"] if r["function"] == fun and r["condition"] == "v0"), None)
        append(fun + "_primary","IV.C Fig. 4","B7",claim,[r["killed"],r["panel"]] if r else None,
               r["panel"] if r else None,"tables/mutation_summary.csv")
    append("safe_divide_extension","IV.C Tabla III","B7",[[2,6],[3,6],[6,6]],
           [[r["killed"],r["denominator"]] for r in sv["safe_divide"]],3,"tables/survivor_extension_summary.csv")
    append("safe_divide_coverage","IV.C","B7",[[3,3,2,2]]*3,
           [[r[k] for k in ("line_numerator","line_denominator","edge_numerator","edge_denominator")]
            for r in sv["coverage"]],3,"tables/coverage.csv")
    append("surviving_programs","IV.C","B7",5,sv["survivors"],"unique mutant IDs","tables/survivors.csv")
    append("safe_divide_guard_and_raise","IV.C","B7",[1,3],
           [sv["classifications"].get(k,0) for k in ("distinguished_by_contract_case","contract_unspecified")],
           "safe_divide survivors", "tables/survivors.csv")
    sd = next(iter(sv["slugify"]),{})
    append("slugify_finite_panel","IV.C","B7",[19608,0],
           [sd.get("denominator"),sd.get("differences")] if sd else None,
           sd.get("denominator"),"tables/slugify_differential.csv","Alfabeto y longitudes propios.")
    append("static_dynamic_design","IV.D","B3",[12,13],[d["definitions"],d["cases"]],d["cases"],
           "tables/detector_cases.csv","Panel sintético independiente")
    append("static_dynamic_disagreements","IV.D","B3",[3,4],
           [d["disagreements"].get(k,0) for k in ("alert_but_under_two_lines","no_alert_but_multiple_lines")],
           d["cases"],"tables/detector_disagreements.csv","Panel sintético independiente")
    outsiders = {r["project"]: r for r in s["E5"]}
    boltons = outsiders.get("boltons",{})
    append("boltons_counts","IV.D","B5",[58,38,4,6],
           [boltons.get(k) for k in ("passed","candidates","task_baseline_passed","target_failures")],
           "casos, candidatos, baselines, fallos","tables/external_summary.csv","Commit elegido para extensión nueva.")
    external_static = [r for r in outsiders.values() if r["project"] in ("cookiecutter","fastapi")]
    append("external_static_counts","IV.D","B5",23,sum(r.get("candidates",0) for r in external_static),
           sum(r.get("files",0) for r in external_static),"tables/external_candidates.csv","Muestra de commits nuevos.")
    append("external_original_flow","IV.D","B5",[22,1],None,23,"tables/external_candidates.csv",
           "La muestra previa y su análisis de flujo faltan", "not_reproducible")
    for project, outcome in {r["project"]: r for r in s["E5_runtime"]}.items():
        append(project+"_runtime", "IV.D", "B5", "muestra histórica sin ejecución",
               outcome.get("cases_by_status"), outcome.get("collected"),
               "tables/external_runtime_summary.csv",
               "Ejecución adicional sobre una muestra nueva; se conserva el estado de la muestra histórica.", "not_applicable")
    append("recorded_tool_versions", "III.C", "B2/B3", ["3.12.12","8.4.2","3.3.1"],
           [manifest["versions"][name] for name in ("python","pytest","mutmut")],
           "3 herramientas", "manifest.json")
    append("human_understanding","V","B1/B3/B8","sin medición",None,None,"METRICS.md",
           "Fuera del alcance de la campaña técnica", "not_applicable")
    return rows


def metric_document(s, manifest):
    a, b, m, sv, d = [s[f"E{i}"] for i in range(5)]
    lines = [
        "# Métricas de Assertion Roulette en pytest", "",
        f"Corrida `{manifest['run_id']}` del corpus `{manifest['corpus_id']}`.",
        f"CPython {manifest['versions']['python']}, pytest {manifest['versions']['pytest']} y mutmut {manifest['versions']['mutmut']}.",
        "Fuentes congeladas, logs de pytest por proceso y hashes en [manifest.json](manifest.json), [raw](raw/) y [checksums.sha256](checksums.sha256).",
        "", "## E0 · Corpus y baseline", "",
        "| Condición | Definiciones | Assert | Sin mensaje | Alertas | Casos aprobados |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for condition, row in a["baseline_totals"].items():
        lines.append(f"| {condition} | {row['definitions']} | {row['asserts']} | {row['unlabeled']} | {row['alerts']} | {row['passed']} |")
    lines += [
        "", f"{a['parent_matches']}/{a['revisions']} prompts de revisión contienen su v0 exacta. "
        f"Coincidieron {a['raw_responses_matching_events']}/{a['prompts']} respuestas crudas con eventos recuperados. "
        f"Se observaron {a['observed_tool_events']} eventos de herramientas en el registro disponible. La versión histórica de CLI y el modelo efectivo permanecen sin identificar.",
        f"Las revisiones D/DS verificadas por AST fueron {a['adherent']}/16, con {a['effective']} archivos efectivamente editados. "
        f"Control tuvo {a['control_mapping'].get('matched',0)}/{sum(a['control_mapping'].values())} firmas emparejadas bajo normalización declarada.",
        "", "[Procedencia](provenance.json) · [Baseline](tables/baseline.csv) · [Adherencia](tables/ast_adherence.csv) · [Correspondencias](tables/case_mapping.csv)",
        "", "## E1 · Visibilidad, contenido y reporte", "",
        "| Condición | Modo | Escenarios | Aprobados | Fallos esperados | Excepciones previas | Emitido | Solo fuente | Ausente |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in b["visibility"]:
        if r["scope"] == "all":
            values = [r[k] for k in ("condition","mode","denominator","approved","expected_failures",
                                     "exceptions_before_assert","emitted","source_only","not_shown")]
            lines.append("| " + " | ".join(map(str, values)) + " |")
    lines += [
        "", f"Se recuperaron {b['historical_insertions']} inserciones históricas y {b['historical_distinct_texts']} textos distintos. "
        f"Los {b['controlled_additional_auto']} procesos auto de los 13 escenarios adicionales registraron "
        f"{b['controlled_additional_failed']} fallos y {b['controlled_additional_passed']} aprobaciones. "
        f"Hubo {b['contrasts_adding_input']}/{b['contrasts']} contrastes con un campo de entrada adicional frente a auto. "
        f"Se emitieron {b['incorrect_emitted']}/{b['incorrect_controls']} controles incorrectos.",
        "", f"Procesos conservados por fase: " + ", ".join(f"{k}={v}" for k,v in s["processes_by_phase"].items()) + ".",
        "", "[Fallos](tables/failure_runs.csv) · [Campos](tables/report_fields.csv) · [Pares auto/short](tables/report_pairs.csv) · "
        "[Contenido](tables/message_quality.csv) · [Contrastes](tables/message_contrasts.csv)",
        "", "## E2 · Mutación", "",
        "| Condición | Propuestas | Efectivos | Eliminados | Supervivientes | Indeterminados | No-op | MS % | Macro % |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in m["overall"]:
        values = [r[k] for k in ("condition","offered","panel","killed","survived","indeterminate","no_op")]
        values += [f"{r[k]:.2f}" if r[k] is not None else "—" for k in ("ms_panel_percent","macro_percent")]
        lines.append("| " + " | ".join(map(str, values)) + " |")
    lines += [
        "", f"Divergencias de veredicto: {m['divergences']}/{m['n_transitions']} pares de mutante × revisión.",
        "La campaña histórica se conserva en una tabla separada; sus logs de texto se contrastan por ID y se conserva su procedencia.",
        "", "[Histórico](tables/historical_mutation.csv) · [Panel](tables/mutation_panel.csv) · "
        "[Veredictos](tables/mutation_verdicts.csv) · [Transiciones](tables/mutation_transition_matrix.csv)",
        "", "## E3 · Supervivientes y cobertura", "",
        "| Etapa safe_divide | K/panel | Sentencias vistas | Salidas de if vistas |",
        "|---|---:|---:|---:|",
    ]
    for r, c in zip(sv["safe_divide"], sv["coverage"]):
        lines.append(f"| {r['condition']} | {r['killed']}/{r['denominator']} | "
                     f"{c['line_numerator']}/{c['line_denominator']} | {c['edge_numerator']}/{c['edge_denominator']} |")
    lines += ["", "La etapa de texto exacto añade un oráculo fuera del contrato recuperado."]
    for r in sv["slugify"]:
        lines.append(f"Slugify tuvo {r['differences']} diferencias en {r['denominator']} cadenas del panel finito. "
                     "El argumento para el carácter X usa el alfabeto de salida del regex y el dominio str.")
    lines += [
        "", "[Mutantes supervivientes](tables/survivors.csv) · [Casos añadidos](tables/contract_cases.csv) · "
        "[Cobertura](tables/coverage.csv) · [Diferencial](tables/slugify_differential.csv)",
        "", "## E4 · Alcance del detector", "",
        f"{d['definitions']} definiciones, {d['cases']} casos. Los estados por nodeid coincidieron con y sin traza.",
        "", "| Alerta | Alcanzó ≥2 líneas | Casos |", "|---|---|---:|",
    ]
    for r in d["cross"]:
        lines.append(f"| {'Sí' if r['alert'] else 'No'} | {'Sí' if r['multiple_lines'] else 'No'} | {r['numerator']} |")
    lines += ["", "[Casos](tables/detector_cases.csv) · [Trazas](tables/assertion_trace.csv)",
              "", "## E5 · Extensión externa", "",
              "| Proyecto | Módulos estáticos | Candidatos | Casos aprobados | Baselines de tareas | Fallos objetivo |",
              "|---|---:|---:|---:|---:|---:|"]
    for r in s["E5"]:
        values = [r.get(k, "—") for k in ("project","files","candidates","passed","task_baseline_passed","target_failures")]
        lines.append("| " + " | ".join(map(str, values)) + " |")
    lines += ["", "El muestreo externo usa commits elegidos para esta extensión."]
    latest = {r["project"]: r for r in s["E5_runtime"]}
    for r in latest.values():
        outcomes = r.get("cases_by_status", {})
        lines.append(f"Ejecución adicional de {r['project']}: {outcomes.get('passed', '—')}/{r.get('collected', '—')} "
                     f"casos aprobados. Estado del proceso {r['status']}. [Evidencia]({r['evidence_path']}).")
    if s["E5_runtime"]:
        lines.append("Los intentos previos conservan el bloqueo del par AF_UNIX en el sandbox exterior "
                     "y el fallo CRLF previo a aplicar los atributos del checkout. "
                     "[Historial de ejecución adicional](tables/external_runtime_summary.csv).")
    lines += [
        "", "[Corpus externo](tables/external_corpus.csv) · [Candidatos](tables/external_candidates.csv) · [Ejecuciones](tables/external_runs.csv)",
        "", "## Observaciones técnicas", "",
        "| ID | Evidencia | Atención | Limitación residual |",
        "|---|---|---|---|",
        "| B1 | E0, E1 y transiciones E2 | Verificación estructural y reporte pareado | Intervención histórica concentrada en dos tests |",
        "| B2 | Fuentes, diffs y procesos E2 | Panel de cuatro condiciones ejecutado | Panel complementario exacto del avance ausente |",
        "| B3 | Reportes E1 y trazas E4 | Alcance y presentación observados | La comprensión humana queda fuera del protocolo |",
        "| B4 | Procedencia y AST E0 | Prompts, respuestas y eventos recuperados | Identidad del modelo efectivo y versión CLI desconocidas |",
        "| B5 | Corpus E0 y extensión E5 | Boltons ejecutado y dos muestras estáticas | Dos tareas de first, commits nuevos y alcance local |",
        "| B6 | Firmas v0–Control | Pareo explícito bajo normalización | Igualdad de firmas bajo las reglas declaradas |",
        "| B7 | E3, diffs y cobertura | Extensiones de oráculo y caso contractual | Diferencial finito y dependencias originales |",
        "| B8 | Inventario, rúbrica y controles E1 | Comparación por campos visibles | Valoración técnica sin validación humana independiente |",
        "", "Afirmaciones y discrepancias en [claim_audit.csv](claim_audit.csv).",
    ]
    return "\n".join(lines) + "\n"


def export(output):
    manifest = read(output / "manifest.json")
    rows = defaultdict(list)
    for path in sorted((output / "raw/derived").glob("E?.json")):
        for table, values in read(path).items():
            rows[table].extend(values)
    extensions = [p for p in (output / "extensions").glob("E5-runtime-*")
                  if (p / "manifest.json").exists()]
    for extension in sorted(extensions, key=lambda p: read(p / "manifest.json")["started_utc"]):
        path = extension / "summary.json"
        if not path.is_file():
            continue
        for observation in read(path):
            relative = observation.get("evidence_path", str(path.relative_to(output)))
            rows["external_runtime_summary"].append({
                "row_id": f"external_runtime_summary:{len(rows['external_runtime_summary']) + 1:04}",
                "run_id": manifest["run_id"], "experiment_id": "E5x", "corpus_id": manifest["corpus_id"],
                "attempt_started_utc": read(extension / "manifest.json")["started_utc"],
                "source_commit": manifest["source_commit"], "evidence_path": relative,
                "evidence_sha256": sha((output / relative).read_bytes()), **observation,
            })
    source_rows = {(r["scenario_id"], r["mode"], r["condition"]): r for r in rows["report_fields"]}
    for (scenario, mode, condition), revised in source_rows.items():
        if condition == "v0":
            continue
        original = source_rows[scenario, mode, "v0"]
        ref = revised["evidence_path"]
        properties = ("expression_visible", "input_visible", "expected_value_visible", "actual_visible",
                      "property_type_visible", "exception_context_visible")
        rows["report_condition_pairs"].append({
            "row_id": f"report_condition_pairs:{len(rows['report_condition_pairs']) + 1:04}",
            "run_id": manifest["run_id"], "experiment_id": "E1", "corpus_id": manifest["corpus_id"],
            "source_commit": manifest["source_commit"], "condition": condition, "scenario_id": scenario,
            "mode": mode, "v0_visibility": original["visibility"], "revised_visibility": revised["visibility"],
            "fields_gained": [key for key in properties if revised[key] and not original[key]],
            "fields_lost": [key for key in properties if original[key] and not revised[key]],
            "evidence_path": ref, "evidence_sha256": sha((output / ref).read_bytes()),
            "baseline_evidence_path": original["evidence_path"],
        })
    for table, group in rows.items():
        for row in group:
            if not row["evidence_path"]:
                path = f"raw/derived/{row['experiment_id']}.json"
                row["evidence_path"] = path
                row["evidence_sha256"] = sha((output / path).read_bytes())
    for i, ((condition, previous, revised), n) in enumerate(sorted(Counter(
        (r["condition"], r["v0_verdict"], r["revised_verdict"]) for r in rows["mutation_transitions"]
    ).items()), 1):
        subset = [r for r in rows["mutation_transitions"] if r["condition"] == condition]
        evidence = "raw/derived/E2.json"
        rows["mutation_transition_matrix"].append(dict(
            row_id=f"mutation_transition_matrix:{i:04}", run_id=manifest["run_id"], experiment_id="E2",
            corpus_id=manifest["corpus_id"], source_commit=manifest["source_commit"], condition=condition,
            evidence_path=evidence, evidence_sha256=sha((output / evidence).read_bytes()), v0_verdict=previous,
            revised_verdict=revised, numerator=n, denominator=len(subset), unit="mutant"))
    reconcile(rows, output)
    for table in TABLES:
        csv_file(output / "tables" / f"{table}.csv", rows[table], [*COMMON, *EMPTY_COLUMNS.get(table, ())])
    summary = summarize(rows, output)
    dump(output / "summary.json", summary)
    csv_file(output / "claim_audit.csv", claim_audit(summary, manifest), CLAIM_FIELDS)
    (output / "METRICS.md").write_text(metric_document(summary, manifest), encoding="utf-8")
    checksum = output / "checksums.sha256"
    checksum.write_text("".join(f"{sha(p.read_bytes())}  {p.relative_to(output)}\n"
                                for p in sorted(output.rglob("*")) if p.is_file() and p != checksum))
