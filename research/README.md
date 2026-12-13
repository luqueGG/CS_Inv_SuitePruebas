# Validación experimental offline

Corrida principal `20261213T015121Z-c83a2490`. Entrega en [METRICS.md](../artifacts/research/20261213T015121Z-c83a2490/METRICS.md), con [resumen JSON](../artifacts/research/20261213T015121Z-c83a2490/summary.json), [auditoría de afirmaciones](../artifacts/research/20261213T015121Z-c83a2490/claim_audit.csv) y [tablas](../artifacts/research/20261213T015121Z-c83a2490/tables/).

Fuentes iniciales en `artifacts/pilot_codex_run`. El inventario registra el SHA-256 original de los dos DOCX, el ZIP, las suites, prompts, registros y fuentes. El código y los paneles están en [protocol](protocol/), los metadatos de origen externos se conservan en `raw/e5/*/origin.json` y las pruebas de las fases en `raw/E*/*/001/reports/`. La versión histórica informada en el manifiesto local es Python 3.14.10, pytest 9.2.0 y mutmut 3.8.1. La campaña independiente usa Python 3.12.12, pytest 8.4.2 y mutmut 3.3.1.

## Entorno

Se descargaron el intérprete con uv y las ruedas de dependencias en un paso separado. El entorno original del proyecto se conservó. La receta de un entorno equivalente usa un Linux x86-64 con Bubblewrap, libseccomp y Python 3.12.12. El lock incluye dependencias transitivas y hashes. Los binarios y paquetes se montan de solo lectura. Las ejecuciones limpian el entorno, bloquean sockets y procesos hijos para E0–E5 y aíslan el PID y el sistema de archivos. El control local de E5 adicional permite hilos y pares anónimos AF_UNIX para asyncio. Los límites por proceso se registran en [isolated.py](isolated.py).

```bash
env UV_CACHE_DIR=/tmp/ar-uv-cache UV_PYTHON_INSTALL_DIR=/tmp/ar-python uv python install 3.12.12
/tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu/bin/python3.12 -m pip download --require-hashes -r research/environment/requirements.lock --dest /tmp/ar-wheels
/tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu/bin/python3.12 -m pip install --no-index --require-hashes --find-links /tmp/ar-wheels --target /tmp/ar-deps -r research/environment/requirements.lock
```

## Ejecutar y reconstruir

Comandos ejecutados desde la raíz del proyecto. El primer comando crea un ID único bajo el directorio padre. `--phase E0`, `--phase E1` y demás fases pueden repetirse como argumentos. E1 y E2 requieren E0 en la misma corrida y E3 requiere E2. `--resume` recibe el directorio exacto de la corrida y comprueba fuentes, protocolos, herramientas y corpus. Una ejecución interrumpida conserva los eventos escritos y no sustituye procesos ya registrados.

```bash
export PYTHONPATH=src:/tmp/ar-deps
/tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu/bin/python3.12 -B -m research --corpus artifacts/pilot_codex_run --external /tmp/ar-extern --output artifacts/research
/tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu/bin/python3.12 -B -m research --rebuild --output artifacts/research/20261213T015121Z-c83a2490
PYTHONPATH=src:. .venv/bin/python -B -m pytest -o addopts= -p no:cacheprovider -q
```

Para reejecutar la extensión estática offline, cada subdirectorio de `raw/e5/` de la corrida archivada contiene el `origin.json` y los archivos concretos de su commit. Se copia este árbol a `/tmp/ar-extern` y se pasa con `--external`. Los fixtures revisados de E5 adicional están en la carpeta `extensions/*/inputs`. Las dependencias están en [el segundo lock](extensions/external-requirements.lock).

```bash
env PYTHONPATH=src:/tmp/ar-deps /tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu/bin/python3.12 -B -c 'import sys; from pathlib import Path; from research.extensions.external_runtime import run; print(run(*map(Path, sys.argv[1:])))' artifacts/research/20261213T015121Z-c83a2490 /tmp/ar-extern /tmp/ar-extern-runtime /tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu /tmp/ar-external-deps
```

`--rebuild` reconcilia identificadores, evidencia, paneles efectivos y denominadores a partir de observaciones locales. Las métricas por evento se extraen durante cada fase y se conservan en `raw/derived/` con referencias al stdout, XML, traza, entradas o diff correspondiente. El manifiesto conserva los archivos de procedencia y los checksums del acta técnica. La copia comprimida conserva las fuentes y registros crudos en almacenamiento local. El índice de su SHA-256 está en [evidence_archive.sha256](evidence_archive.sha256).

El panel del suplemento posterior y los commits originales E5 quedaron sin recuperar. Los hashes y marcas UTC identifican la evidencia de esta corrida. La identidad del modelo efectivo y la versión CLI histórica siguen sin aparecer en los registros recuperados.

En E5 adicional se conservaron tres intentos. Primero falló el control de comunicación AF_UNIX por el sandbox exterior y Cookiecutter registró un fallo de fin de línea. Se repitió FastAPI con el mismo Bubblewrap y su filtro propio fuera de ese sandbox exterior. Luego se verificó el atributo de checkout `*crlf* eol=crlf` del commit de Cookiecutter y se repitió solo ese proyecto con el fixture materializado conforme al atributo. El runner monta copias con permisos de archivo locales. En la prueba de permisos de Cookiecutter se comparó el modo del archivo fuente materializado con el del destino en ese entorno.

Las dos verificaciones de código registraron 66 pruebas del repositorio y 16 pruebas del detector y del pipeline sobre el entorno CPython/pytest fijado. Las 1.612 entradas del inventario se verificaron al cierre sin diferencias. La corrida principal y sus extensiones incluyen un control de confinamiento separado.
