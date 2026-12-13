# Métricas de Assertion Roulette en pytest

Corrida `20261213T015121Z-c83a2490` del corpus `codex-6d4908408adb1eeb`.
CPython 3.12.12, pytest 8.4.2 y mutmut 3.3.1.
Fuentes congeladas, logs de pytest por proceso y hashes en [manifest.json](manifest.json), [raw](raw/) y [checksums.sha256](checksums.sha256).

## E0 · Corpus y baseline

| Condición | Definiciones | Assert | Sin mensaje | Alertas | Casos aprobados |
|---|---:|---:|---:|---:|---:|
| v0 | 24 | 14 | 14 | 2 | 101 |
| control | 19 | 12 | 12 | 2 | 101 |
| D | 24 | 14 | 12 | 0 | 101 |
| DS | 24 | 14 | 10 | 0 | 101 |

24/24 prompts de revisión contienen su v0 exacta. Coincidieron 32/32 respuestas crudas con eventos recuperados. Se observaron 0 eventos de herramientas en el registro disponible. La versión histórica de CLI y el modelo efectivo permanecen sin identificar.
Las revisiones D/DS verificadas por AST fueron 16/16, con 4 archivos efectivamente editados. Control tuvo 101/101 firmas emparejadas bajo normalización declarada.

[Procedencia](provenance.json) · [Baseline](tables/baseline.csv) · [Adherencia](tables/ast_adherence.csv) · [Correspondencias](tables/case_mapping.csv)

## E1 · Visibilidad, contenido y reporte

| Condición | Modo | Escenarios | Aprobados | Fallos esperados | Excepciones previas | Emitido | Solo fuente | Ausente |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| v0 | auto | 17 | 1 | 16 | 2 | 0 | 0 | 17 |
| v0 | short | 17 | 1 | 16 | 2 | 0 | 0 | 17 |
| D | auto | 17 | 1 | 16 | 2 | 3 | 11 | 3 |
| D | short | 17 | 1 | 16 | 2 | 3 | 0 | 14 |
| DS | auto | 17 | 1 | 16 | 2 | 14 | 0 | 3 |
| DS | short | 17 | 1 | 16 | 2 | 14 | 0 | 3 |

Se recuperaron 6 inserciones históricas y 4 textos distintos. Los 39 procesos auto de los 13 escenarios adicionales registraron 36 fallos y 3 aprobaciones. Hubo 0/16 contrastes con un campo de entrada adicional frente a auto. Se emitieron 5/5 controles incorrectos.

Procesos conservados por fase: E0=32, E1=102, E1b=21, E2=392, E3=16, E4=2, E5=11, E5x=6, check=1.

[Fallos](tables/failure_runs.csv) · [Campos](tables/report_fields.csv) · [Pares auto/short](tables/report_pairs.csv) · [Contenido](tables/message_quality.csv) · [Contrastes](tables/message_contrasts.csv)

## E2 · Mutación

| Condición | Propuestas | Efectivos | Eliminados | Supervivientes | Indeterminados | No-op | MS % | Macro % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| v0 | 100 | 98 | 93 | 5 | 0 | 2 | 94.90 | 90.77 |
| control | 100 | 98 | 93 | 5 | 0 | 2 | 94.90 | 90.77 |
| D | 100 | 98 | 93 | 5 | 0 | 2 | 94.90 | 90.77 |
| DS | 100 | 98 | 93 | 5 | 0 | 2 | 94.90 | 90.77 |

Divergencias de veredicto: 0/294 pares de mutante × revisión.
La campaña histórica se conserva en una tabla separada; sus logs de texto se contrastan por ID y se conserva su procedencia.

[Histórico](tables/historical_mutation.csv) · [Panel](tables/mutation_panel.csv) · [Veredictos](tables/mutation_verdicts.csv) · [Transiciones](tables/mutation_transition_matrix.csv)

## E3 · Supervivientes y cobertura

| Etapa safe_divide | K/panel | Sentencias vistas | Salidas de if vistas |
|---|---:|---:|---:|
| baseline | 2/6 | 3/3 | 2/2 |
| denominator_one | 3/6 | 3/3 | 2/2 |
| exact_error_text | 6/6 | 3/3 | 2/2 |

La etapa de texto exacto añade un oráculo fuera del contrato recuperado.
Slugify tuvo 0 diferencias en 11111 cadenas del panel finito. El argumento para el carácter X usa el alfabeto de salida del regex y el dominio str.

[Mutantes supervivientes](tables/survivors.csv) · [Casos añadidos](tables/contract_cases.csv) · [Cobertura](tables/coverage.csv) · [Diferencial](tables/slugify_differential.csv)

## E4 · Alcance del detector

12 definiciones, 13 casos. Los estados por nodeid coincidieron con y sin traza.

| Alerta | Alcanzó ≥2 líneas | Casos |
|---|---|---:|
| No | No | 3 |
| No | Sí | 5 |
| Sí | No | 4 |
| Sí | Sí | 1 |

[Casos](tables/detector_cases.csv) · [Trazas](tables/assertion_trace.csv)

## E5 · Extensión externa

| Proyecto | Módulos estáticos | Candidatos | Casos aprobados | Baselines de tareas | Fallos objetivo |
|---|---:|---:|---:|---:|---:|
| boltons | 5 | 61 | 41 | 4 | 6 |
| fastapi | 2 | 100 | — | — | — |
| cookiecutter | 3 | 20 | — | — | — |

El muestreo externo usa commits elegidos para esta extensión.
Ejecución adicional de fastapi: 104/104 casos aprobados. Estado del proceso passed. [Evidencia](extensions/E5-runtime-daf9c478/raw/E5x/fastapi/001/process.json).
Ejecución adicional de cookiecutter: 44/44 casos aprobados. Estado del proceso passed. [Evidencia](extensions/E5-runtime-a6f46a12/raw/E5x/cookiecutter/001/process.json).
Los intentos previos conservan el bloqueo del par AF_UNIX en el sandbox exterior y el fallo CRLF previo a aplicar los atributos del checkout. [Historial de ejecución adicional](tables/external_runtime_summary.csv).

[Corpus externo](tables/external_corpus.csv) · [Candidatos](tables/external_candidates.csv) · [Ejecuciones](tables/external_runs.csv)

## Observaciones técnicas

| ID | Evidencia | Atención | Limitación residual |
|---|---|---|---|
| B1 | E0, E1 y transiciones E2 | Verificación estructural y reporte pareado | Intervención histórica concentrada en dos tests |
| B2 | Fuentes, diffs y procesos E2 | Panel de cuatro condiciones ejecutado | Panel complementario exacto del avance ausente |
| B3 | Reportes E1 y trazas E4 | Alcance y presentación observados | La comprensión humana queda fuera del protocolo |
| B4 | Procedencia y AST E0 | Prompts, respuestas y eventos recuperados | Identidad del modelo efectivo y versión CLI desconocidas |
| B5 | Corpus E0 y extensión E5 | Boltons ejecutado y dos muestras estáticas | Dos tareas de first, commits nuevos y alcance local |
| B6 | Firmas v0–Control | Pareo explícito bajo normalización | Igualdad de firmas bajo las reglas declaradas |
| B7 | E3, diffs y cobertura | Extensiones de oráculo y caso contractual | Diferencial finito y dependencias originales |
| B8 | Inventario, rúbrica y controles E1 | Comparación por campos visibles | Valoración técnica sin validación humana independiente |

Afirmaciones y discrepancias en [claim_audit.csv](claim_audit.csv).
