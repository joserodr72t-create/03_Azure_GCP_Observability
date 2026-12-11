"""API de inventario del aula para Cloud Run.

Tres señales de observabilidad:
  - Logs estructurados (JSON por stdout) correlacionados con la traza de la petición.
  - Trazas OpenTelemetry exportadas por OTLP a Cloud Trace (Telemetry API).
  - Métricas: las de Cloud Run y una métrica basada en logs (se crea en la práctica).

Interruptores de fallo (variables de entorno; "true" activa, "false" o ausente no):
  delay               -> espera aleatoria < 1 s en /inventory/<producto>
  uptimecheckfailure  -> /healthy devuelve HTTP 500
"""
import json
import os
import random
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON


def activo(nombre):
    return os.getenv(nombre, "false").strip().lower() in ("1", "true", "si", "sí", "yes")


INVENTARIO = {"I-1": 10, "I-2": 20, "I-3": 30}
RETARDO = activo("delay")
FALLO_SALUD = activo("uptimecheckfailure")
SERVICIO = os.getenv("K_SERVICE", "inventario-local")
REVISION = os.getenv("K_REVISION", "local")


# --- Trazas: en Cloud Run se exportan a Cloud Trace por OTLP; en local, a la consola ---
def configurar_trazas():
    if "K_SERVICE" in os.environ:
        import google.auth
        from google.auth.transport.requests import AuthorizedSession
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        credenciales, proyecto = google.auth.default()
        exportador = OTLPSpanExporter(
            endpoint="https://telemetry.googleapis.com/v1/traces",
            session=AuthorizedSession(credenciales),
        )
    else:
        proyecto, exportador = "local", ConsoleSpanExporter()
    recurso = Resource.create({
        "service.name": SERVICIO,
        "service.version": REVISION,
        "gcp.project_id": proyecto,
    })
    # Laboratorio: se muestrea el 100 % de las peticiones.
    proveedor = TracerProvider(resource=recurso, sampler=ALWAYS_ON)
    proveedor.add_span_processor(BatchSpanProcessor(exportador))
    trace.set_tracer_provider(proveedor)
    return proveedor, proyecto


PROVEEDOR, PROYECTO = configurar_trazas()
tracer = trace.get_tracer("inventario")


# --- Logs: una línea JSON por evento; Cloud Run la guarda en jsonPayload ---
def log(severidad, mensaje, **campos):
    entrada = {"severity": severidad, "message": mensaje, "revision": REVISION, **campos}
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        entrada["logging.googleapis.com/trace"] = f"projects/{PROYECTO}/traces/{ctx.trace_id:032x}"
        entrada["logging.googleapis.com/spanId"] = f"{ctx.span_id:016x}"
        entrada["logging.googleapis.com/trace_sampled"] = ctx.trace_flags.sampled
    print(json.dumps(entrada, ensure_ascii=False), flush=True)


@asynccontextmanager
async def ciclo_de_vida(app):
    log("INFO", "Arranque", event="arranque", retardo=RETARDO, fallo_salud=FALLO_SALUD)
    yield
    PROVEEDOR.shutdown()  # envía los spans pendientes antes de que Cloud Run pare la instancia


app = FastAPI(title="Inventario del aula", lifespan=ciclo_de_vida)


@app.middleware("http")
async def cabecera_traza(request: Request, call_next):
    respuesta = await call_next(request)
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        respuesta.headers["X-Trace-Id"] = f"{ctx.trace_id:032x}"
    return respuesta


@app.get("/healthy", response_class=PlainTextResponse)
def healthy():
    if FALLO_SALUD:
        log("ERROR", "Comprobación de salud forzada a fallar", event="salud_fallida")
        return PlainTextResponse("Error", status_code=500)
    return "All Izz Well"


@app.get("/inventory")
def inventory_list():
    return [INVENTARIO]


@app.get("/inventory/{productid}")
def inventory(productid: str):
    with tracer.start_as_current_span("consultar_inventario") as span:
        span.set_attribute("inventario.producto", productid)
        if RETARDO:
            with tracer.start_as_current_span("retardo_simulado"):
                time.sleep(random.random())
        qty = INVENTARIO.get(productid)
        span.set_attribute("inventario.encontrado", qty is not None)
        if qty is None:
            # Incidente deliberado: el cliente recibe HTTP 200 aunque el producto no existe.
            log("WARNING", f"Producto desconocido: {productid}",
                event="producto_desconocido", productid=productid)
            qty = -1
    return {"productid": productid, "qty": qty}


# /healthy queda fuera de las trazas: el uptime check lo llama cada minuto desde varias regiones.
FastAPIInstrumentor.instrument_app(app, excluded_urls="healthy", exclude_spans=["send", "receive"])
