# Protocolo del piloto

## Unidad y condiciones

La unidad es una de las ocho funciones deterministas de `configs/pilot.json`. Para cada función se genera una suite pytest inicial `v0`. Cada revisión recibe esa misma versión, con el mismo modelo, temperatura, límite de generación y un turno de feedback.

| Condición | Instrucción de revisión |
|---|---|
| Control | Mejorar claridad y mantenibilidad con feedback genérico. |
| D | En cada test marcado, añadir exactamente los mensajes necesarios para dejar una sola aserción sin mensaje. |
| DS | En cada test marcado, añadir mensajes a todas las aserciones sin mensaje. |

D y DS reciben las líneas identificadas por el detector. Los mensajes nuevos deben ser cadenas literales no vacías y el AST debe permanecer idéntico al de `v0` al retirar los mensajes autorizados. Las revisiones fuera de política quedan registradas con el motivo y sin evaluación. Si `v0` no contiene tests marcados, D y DS deben preservar su AST. Los prompts se cargan de `prompts/` y se guardan ya renderizados.

## Medición

- **AR** mide el número de tests marcados, aserciones sin mensaje y aserciones totales. El detector marca un test a partir de dos instrucciones `assert` sin mensaje. Sus límites están descritos en [criterios_detector.md](criterios_detector.md).
- **Panel** contiene los mutantes que mutmut genera para la función objetivo con el mismo archivo fuente, con la opción de limitar la generación a líneas cubiertas desactivada. Se comprueba que las ejecuciones disponibles tengan los mismos identificadores. El piloto conserva los veredictos individuales.
- **MS_panel** se calcula como `100 × K / (K + S)` sobre un panel no vacío, con `K` mutantes eliminados y `S` supervivientes. Un mutante sin pruebas que lo ejerzan cuenta como superviviente. Cuando todos los veredictos están resueltos, `M = K + S`. Si el panel presenta discrepancias, quedan veredictos indeterminados o la suite base no pasa pytest, el puntaje queda vacío y se registra el motivo.

Este piloto es descriptivo. Los resultados de mutación se registran después de la generación y quedan fuera del feedback.
