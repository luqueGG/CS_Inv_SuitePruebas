# Conservación de artefactos

No se eliminaron archivos ni se modificaron el corpus histórico, sus registros, los DOCX o los módulos del piloto. La comprobación posterior volvió a calcular SHA-256 de las 1.612 rutas del inventario inicial y encontró coincidencia completa.

El ejecutor copia fuentes revisadas y suites a una entrada temporal de solo lectura dentro de Bubblewrap. El mapa histórico de archivos y copias se incluye en provenance.json. Los originales y las corridas anteriores permanecen en disco. La regla de Git expone las tablas, el manifiesto y el resumen saneados de la corrida final. Los reportes crudos y las corridas previas permanecen en almacenamiento local.
