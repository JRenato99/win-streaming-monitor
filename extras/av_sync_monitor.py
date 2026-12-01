"""
Monitor de sincronización Audio-Video para señales OTT.

Detecta desincronización (lip-sync error) comparando los Presentation Time
Stamps (PTS) de los paquetes de audio y video del contenedor.

Umbrales por defecto basados en ITU-R BT.1359:
    - Tolerable:  audio entre -125 ms y +45 ms respecto al video
    - Detectable: |drift| > 40 ms  -> warning
    - Molesto:    |drift| > 100 ms -> critical

Requisitos:
    pip install av numpy
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

import av

logger = logging.getLogger(__name__)


@dataclass
class SyncEvent:
    """Evento emitido cuando se detecta desincronización."""
    timestamp: float       # epoch en el que se detectó
    drift_ms: float        # +: audio adelantado | -: audio atrasado
    severity: str          # 'warning' o 'critical'
    message: str           # texto listo para log/UI


class AVSyncMonitor:
    """
    Monitor de sincronización audio-video.

    Uso típico:
        def alerta(ev):
            print(ev.message)

        mon = AVSyncMonitor("https://cdn.example.com/stream.m3u8",
                            on_desync=alerta)
        mon.start()
        ...
        mon.stop()
    """

    def __init__(
        self,
        source: str,
        warning_threshold_ms: float = 40.0,
        critical_threshold_ms: float = 100.0,
        alert_cooldown_sec: float = 2.0,
        window_size: int = 60,
        on_desync: Optional[Callable[[SyncEvent], None]] = None,
        open_options: Optional[dict] = None,
    ):
        """
        Args:
            source: URL o ruta del stream (HLS, DASH, RTMP, MP4, etc.)
            warning_threshold_ms: drift |x| >= warning -> severity 'warning'
            critical_threshold_ms: drift |x| >= critical -> severity 'critical'
            alert_cooldown_sec: tiempo mínimo entre alertas para evitar flooding
            window_size: tamaño del buffer circular de PTS
            on_desync: callback que recibe un SyncEvent. Si None se loguea.
            open_options: dict de opciones para av.open (p. ej. headers HLS)
        """
        self.source = source
        self.warning_threshold_ms = warning_threshold_ms
        self.critical_threshold_ms = critical_threshold_ms
        self.alert_cooldown_sec = alert_cooldown_sec
        self.on_desync = on_desync or self._default_handler
        self.open_options = open_options or {}

        self._audio_pts = deque(maxlen=window_size)
        self._video_pts = deque(maxlen=window_size)
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_alert_ts = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ API

    def start(self) -> None:
        """Arranca el hilo de monitoreo (no bloqueante)."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run, name="AVSyncMonitor", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Detiene el monitoreo."""
        self._running = False
        if self._thread:
            self._thread.join(timeout=timeout)
            self._thread = None

    def current_drift_ms(self) -> Optional[float]:
        """Drift instantáneo audio-video (None si aún no hay datos)."""
        with self._lock:
            if not self._audio_pts or not self._video_pts:
                return None
            return (self._audio_pts[-1] - self._video_pts[-1]) * 1000.0

    # -------------------------------------------------------------- internos

    @staticmethod
    def _default_handler(event: SyncEvent) -> None:
        logger.warning("[%s] %s", event.severity.upper(), event.message)

    def _emit_if_desync(self, drift_ms: float) -> None:
        abs_d = abs(drift_ms)
        if abs_d < self.warning_threshold_ms:
            return

        now = time.time()
        if now - self._last_alert_ts < self.alert_cooldown_sec:
            return
        self._last_alert_ts = now

        severity = "critical" if abs_d >= self.critical_threshold_ms else "warning"
        direction = "adelantado" if drift_ms > 0 else "atrasado"
        msg = (
            f"Desincronización A/V: audio {direction} {abs_d:.1f} ms "
            f"respecto al video (umbral {self.warning_threshold_ms:.0f} ms)"
        )
        event = SyncEvent(
            timestamp=now, drift_ms=drift_ms, severity=severity, message=msg
        )
        try:
            self.on_desync(event)
        except Exception:
            logger.exception("Error ejecutando callback on_desync")

    def _run(self) -> None:
        try:
            container = av.open(self.source, options=self.open_options, timeout=10)
        except av.AVError as e:
            logger.error("No se pudo abrir el stream %s: %s", self.source, e)
            self._running = False
            return

        try:
            audio_stream = next(
                (s for s in container.streams if s.type == "audio"), None
            )
            video_stream = next(
                (s for s in container.streams if s.type == "video"), None
            )
            if not audio_stream or not video_stream:
                logger.error("El stream debe contener pistas de audio y video")
                return

            a_tb = float(audio_stream.time_base)
            v_tb = float(video_stream.time_base)

            last_a: Optional[float] = None
            last_v: Optional[float] = None

            for packet in container.demux(audio_stream, video_stream):
                if not self._running:
                    break
                if packet.pts is None:  # paquetes de "flush"
                    continue

                t = packet.pts * (a_tb if packet.stream.type == "audio" else v_tb)

                with self._lock:
                    if packet.stream.type == "audio":
                        last_a = t
                        self._audio_pts.append(t)
                    else:
                        last_v = t
                        self._video_pts.append(t)

                if last_a is not None and last_v is not None:
                    self._emit_if_desync((last_a - last_v) * 1000.0)
        except av.AVError as e:
            logger.error("Error leyendo el stream: %s", e)
        finally:
            container.close()
            self._running = False
