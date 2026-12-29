"""Langfuse tracing of LLM work (W5b S7, decisions GD4 and GD4a).

One trace per question, one span per step. Three rules:

* **Fail open.** Spans go to a bounded in-memory queue (2,048) that a
  background thread sends; a full queue drops spans. Every call into the SDK
  is guarded: a tracing failure is logged once and never reaches the answer.
* **Customer text is opt-in.** Questions, prompts, passages, titles and
  answers may only be passed as ``text_input`` / ``text_output``, which are
  dropped unless ``NEXUS_LANGFUSE_CAPTURE_TEXT`` is on. Everything else (IDs,
  scores, counts, timings, error codes) is always sent.
* **Every span carries the tenant**, so a tenant's traces can be found and
  deleted (Q31).

Spans are created from their parent object, never from "the current span":
the answer is an async generator that runs across tasks, where a
context-based current span would leak or get lost.
"""

import asyncio
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

import structlog

from app.core.tenancy import TenantContext

if TYPE_CHECKING:
    from opentelemetry.sdk.trace.export import SpanExporter

    from app.core.config import Settings

logger = structlog.get_logger(__name__)

EXPORT_TIMEOUT_SECONDS = 5  # one send to Langfuse, retries included
SHUTDOWN_TIMEOUT_SECONDS = 5.0


class Tracing:
    def __init__(self, client: Any | None, *, capture_text: bool, environment: str) -> None:
        self._client = client
        self._environment = environment
        self.capture_text = capture_text
        self._failure_logged = False

    @classmethod
    def off(cls) -> Self:
        return cls(None, capture_text=False, environment="")

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def query(self, tenant: TenantContext, *, text_input: str, **fields: Any) -> "Span":
        """Start the trace of one question. The caller must end it."""
        client = self._client
        if client is None:
            return Span(self, None, {})
        request_id = structlog.contextvars.get_contextvars().get("request_id")
        shared: dict[str, Any] = {
            "trace_name": "query",
            "environment": self._environment,
            "tags": [f"tenant:{tenant.tenant_id}"],
            "metadata": {
                "tenant_id": str(tenant.tenant_id),
                **({"request_id": request_id} if request_id else {}),
            },
        }
        if self.capture_text:
            fields["input"] = text_input
        return self.start(lambda: client.start_observation(name="query", **fields), shared)

    def start(self, create: Callable[[], Any], shared: dict[str, Any]) -> "Span":
        def create_with_shared_attributes() -> Any:
            from langfuse import propagate_attributes

            with propagate_attributes(**shared):  # tenant, tags: on every span
                return create()

        return Span(self, self.guard(create_with_shared_attributes), shared)

    def guard(self, call: Callable[[], Any]) -> Any | None:
        """Run a call into the SDK; its failure is ours to report, never to raise."""
        try:
            return call()
        except Exception as error:
            if not self._failure_logged:  # once per process, not once per span
                self._failure_logged = True
                logger.warning("tracing.failed", error=type(error).__name__)
            return None

    def flush(self) -> None:
        if self._client is not None:
            self.guard(self._client.flush)

    def shutdown(self, timeout: float = SHUTDOWN_TIMEOUT_SECONDS) -> None:
        """Send what is queued, but never keep the process alive for it.

        The SDK's own flush has no time limit. A daemon thread gives it one.
        """
        client = self._client
        if client is None:
            return
        sender = threading.Thread(target=lambda: self.guard(client.shutdown), daemon=True)
        sender.start()
        sender.join(timeout)
        if sender.is_alive():
            logger.warning("tracing.shutdown_timeout", seconds=timeout)


class Span:
    """A trace or one of its steps. With tracing off, or broken, it does nothing."""

    def __init__(self, tracing: Tracing, observation: Any | None, shared: dict[str, Any]) -> None:
        self._tracing = tracing
        self._observation = observation
        self._shared = shared

    @contextmanager
    def step(
        self, name: str, as_type: str = "span", *, text_input: object = None, **fields: Any
    ) -> "Iterator[Span]":
        parent = self._observation
        if parent is None:
            span = Span(self._tracing, None, {})
        else:
            if text_input is not None and self._tracing.capture_text:
                fields["input"] = text_input
            span = self._tracing.start(
                lambda: parent.start_observation(name=name, as_type=as_type, **fields),
                self._shared,
            )
        with span:
            yield span

    def record(self, *, text_output: object = None, **fields: Any) -> None:
        observation = self._observation
        if observation is None:
            return
        if text_output is not None and self._tracing.capture_text:
            fields["output"] = text_output
        self._tracing.guard(lambda: observation.update(**fields))

    def end(self, error: BaseException | None = None) -> None:
        """Finish the span. Only the first call counts."""
        observation = self._observation
        if observation is None:
            return
        if isinstance(error, GeneratorExit | asyncio.CancelledError):
            self.record(level="WARNING", status_message="cancelled")
        elif error is not None:
            # The code or the type, never the message: it can quote customer text.
            code = getattr(error, "code", None) or type(error).__name__
            self.record(level="ERROR", status_message=str(code))
        self._observation = None
        self._tracing.guard(observation.end)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.end(error)


def create_tracing(settings: "Settings", *, span_exporter: "SpanExporter | None" = None) -> Tracing:
    """Tracing as configured; off unless ``NEXUS_LANGFUSE_ENABLED``. Opens no connection."""
    public_key, secret_key = settings.langfuse_public_key, settings.langfuse_secret_key
    if not settings.langfuse_enabled or public_key is None or secret_key is None:
        return Tracing.off()

    # Imported only when used: the SDK pulls in OpenTelemetry.
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider

    client = Langfuse(
        public_key=public_key,
        secret_key=secret_key.get_secret_value(),
        base_url=settings.langfuse_base_url,
        timeout=EXPORT_TIMEOUT_SECONDS,
        # Our own provider: the SDK would otherwise register a process-wide
        # one, and other libraries' spans could reach Langfuse. No exit hook:
        # ``shutdown`` above has a time limit, the hook doesn't.
        tracer_provider=TracerProvider(shutdown_on_exit=False),
        span_exporter=span_exporter,
    )
    return Tracing(
        client,
        capture_text=settings.langfuse_capture_text,
        environment=settings.environment.value,
    )
