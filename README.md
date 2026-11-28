# Piloto de Assertion Roulette

Genera pruebas pytest para ocho funciones Python y compara tres revisiones de una misma suite inicial por función. El detector AST mide Assertion Roulette y mutmut evalúa el panel de mutantes de la función correspondiente.

## Instalación y ejecución

Ejecuta estos comandos desde esta carpeta con Python 3.11 o superior.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest
```

Copia `.env.example` a `.env` y completa las credenciales. La configuración del piloto está en `configs/pilot.json`. Los parámetros explícitos del JSON tienen precedencia sobre los del entorno y la clave se lee de `LLM_API_KEY`.

```bash
.venv/bin/python -m ar_pilot.cli run --config configs/pilot.json --output artifacts/pilot_gemini_flash_run
```

El piloto usa Gemini 3.8 Flash. Usa un directorio de salida nuevo al cambiar de modelo. Las corridas de Gemini 4 Hydrogen conservan sus resultados y requieren su configuración original para reanudarse. El comando devuelve un código distinto de cero cuando alguna condición queda sin evaluar. Con `--include-v0-mutations` también se mide el panel de la suite inicial.

## Condiciones y resultados

- **Control** recibe instrucciones generales de revisión y la suite inicial.
- **D** añade mensajes a todas salvo una de las aserciones sin mensaje de cada test marcado.
- **DS** añade mensajes a todas las aserciones sin mensaje de cada test marcado.

La validación AST de D y DS conserva el resto de la estructura del código. Si el modelo se aparta de la política, se registra el motivo junto a su respuesta. El [protocolo](protocolo_piloto.md) define la medición y los controles.

- `comparison.md` y `runs.csv` contienen los valores de AR, el resultado de pytest y `MS_panel` por función y condición.
- `generations.jsonl` contiene los prompts, las respuestas, el modelo informado por la API cuando esté disponible y la relación de cada revisión con su suite inicial.
- `panels/` contiene las identidades y los veredictos de los mutantes.
- `manifest.json` registra los parámetros, las versiones locales y el número de condiciones completas.
- `notes.md` enumera las condiciones que quedaron sin evaluar y sus motivos.

El demo histórico de `artifacts/demo/` es sintético y usa las dos condiciones de la versión anterior.

```bash
.venv/bin/python -m ar_pilot.cli replay --fixture artifacts/demo/generations.jsonl --output artifacts/replay_run
```

## Recuperar una ejecución

Cada directorio de ejecución tiene un `checkpoint.json` que guarda la generación y la evaluación por función y condición. `http_attempts.jsonl` registra el inicio y el resultado de cada solicitud, sus códigos HTTP, las esperas y los identificadores de cuota que informa Gemini. `generation_history.jsonl` guarda los estados que fueron reemplazados por un reintento. Los CSV y los informes se regeneran al salir y el checkpoint permite continuar si el proceso se interrumpe antes de exportarlos.

Verifica primero la disponibilidad con una única llamada al mismo modelo. Revisa el RPM, TPM, RPD y uso del proyecto y modelo en [Google AI Studio](https://aistudio.google.com/rate-limit) antes de continuar. El comando muestra los límites que Gemini incluya en su respuesta.

```bash
.venv/bin/python -m ar_pilot.cli check-provider --config configs/pilot.json
.venv/bin/python -m ar_pilot.cli run --config configs/pilot.json --output artifacts/pilot_gemini_flash_run --resume
```

Usa el mismo directorio y las mismas opciones experimentales que en la ejecución inicial. `--resume` también admite corridas reales anteriores con manifiesto, CSV y generaciones guardados. Reutiliza la misma suite inicial, el código de revisiones disponibles y las mediciones completas. Repite las solicitudes pendientes, los fallos de infraestructura y las evaluaciones locales interrumpidas. Los errores de sintaxis, respuestas vacías, rechazos de política y fallos de las aserciones son resultados terminales de la corrida. Los fallos de infraestructura conservan el puntaje vacío.

La configuración de referencia usa una sola solicitud a la vez, 30 segundos de separación y hasta cinco reintentos en el cliente HTTP. Las esperas base son 15, 30, 60, 120 y 240 segundos. Cada espera efectiva es el máximo entre el intervalo configurado, la espera base con jitter de hasta 20 % y el mayor plazo que indique `Retry-After` o `RetryInfo`. Por eso, con un intervalo de 30 segundos, el primer reintento espera al menos 30 segundos. Una cuota diaria agotada pausa la corrida hasta la medianoche del Pacífico o hasta el plazo informado por Gemini si es posterior. Consulta los [límites oficiales de Gemini](https://ai.google.dev/gemini-api/docs/rate-limits).

En `configs/pilot.json`, `request_interval`, `retries` (0 a 5), `retry_base_delay` y `retry_jitter` controlan el transporte. El modelo, los parámetros de generación, los prompts y las opciones de medición se comprueban al reanudar. Las pruebas de recuperación se ejecutan con mocks mediante `.venv/bin/python -m pytest`.
