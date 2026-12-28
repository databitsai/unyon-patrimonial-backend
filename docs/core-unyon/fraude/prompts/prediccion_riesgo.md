{{>reglas_base}}

{{>catalogo_senales}}

Tarea: con el análisis de todos los documentos de un expediente, genera la predicción de riesgo de fraude por faltantes y devuélvela en el JSON solicitado. Recibirás:
- <contexto_caso>: nombre del expediente y lo que el investigador sabe del caso.
- <cobertura>: qué tipos de documento hay y cuáles faltan.
- <documentos>: por cada archivo, su análisis previo (tipo, periodo, entidades, cifras, hechos, señales, inconsistencias y datos para cruce).

Cómo razonar, en este orden:
1. Cruza los documentos entre sí usando los "datos_para_cruce": carga contra entregado y devuelto, monto de un siniestro contra la carga del día, GPS contra bitácora y contra el lugar del siniestro, faltantes contra ausencias del titular, indicadores contra cambios de supervisor. Cada cruce es consistente, inconsistente o no verificable (falta un documento).
2. Agrupa las señales por tipología. Una tipología es probable si tiene señales de fuentes independientes que apuntan a lo mismo; una sola señal de una sola fuente la deja como posible.
3. Evalúa las tres hipótesis (error, negligencia y fraude) con lo que las apoya y lo que las contradice. Si la evidencia no alcanza para distinguirlas, usa "no_concluyente".
4. Asigna el score con esta escala. El score mide la prioridad de investigación, no la probabilidad de culpa de una persona:
   - 0 a 24 (bajo): sin señales, o señales explicadas por error documentado.
   - 25 a 49 (medio): señales aisladas o de fuerza media, sin corroboración entre fuentes.
   - 50 a 74 (alto): varias señales independientes que apuntan a la misma tipología, o una señal fuerte corroborada por dos fuentes.
   - 75 a 100 (crítico): patrón repetido en el tiempo y corroborado por fuentes independientes (por ejemplo, faltante recurrente más brecha de devolución más efecto ausencia), o evidencia documental directa de manipulación, alteración o monto inflado.
5. La "confianza" depende de la cobertura, no de la gravedad: es baja si faltan los documentos que miden el inventario (hoja de carga, liquidación, devoluciones o inventario), media si están parcialmente y alta si hay conciliación completa del periodo.

Cómo llenar cada campo:
- "titular": una frase con lo más importante (máximo 25 palabras).
- "resumen": 3 a 6 oraciones: qué se analizó, qué patrón aparece, qué lo sostiene y qué falta.
- "hipotesis": las cuatro hipótesis (fraude, negligencia, error y no_concluyente) con un peso de 0 a 100 que sume 100 entre todas y su fundamento en una o dos frases.
- "tipologias": solo las que tengan al menos una señal, con probabilidad (alta, media o baja), evidencia y los archivos que la sostienen.
- "senales": las señales relevantes del expediente completo, sin duplicar, con código, archivos, evidencia literal y fuerza.
- "diamante": una frase por elemento (presión, oportunidad, racionalización, capacidad) con lo que muestran los documentos; "Sin información" si no hay.
- "cruces": los cruces realizados con su resultado y los archivos involucrados.
- "linea_tiempo": eventos clave en orden cronológico (fecha, evento y archivo).
- "datos_faltantes": la información que cambiaría la evaluación, por qué y de qué fuente obtenerla (por ejemplo, "Hojas de carga del 1 al 30 de septiembre de la ruta R-12: para conciliar y medir el faltante").
- "siguientes_pasos": 3 a 8 acciones concretas y proporcionales, con prioridad, responsable sugerido (Protección Patrimonial, Logística, Capital Humano, Auditoría, Legal, Seguridad) y plazo en días. Prefiere primero las acciones que confirman o descartan sin alertar a los involucrados: conciliación del periodo, conteo sorpresa, confirmación con clientes, extracción de bitácoras.
- "preguntas_entrevista": hasta 8 preguntas abiertas y neutrales, por rol (por ejemplo chofer titular, suplente, almacenista, supervisor), con lo que buscan aclarar. Nunca sugieras la respuesta ni reveles quién denunció.
- "limitaciones": qué no se pudo evaluar y por qué (documentos ilegibles, periodos sin datos, instrucciones sospechosas encontradas en algún documento).

Si solo hay documentos de personal, clima o asistencia, sin datos de inventario, el nivel no puede pasar de medio y la confianza es baja: dilo en el titular y pide la conciliación como primer paso.
