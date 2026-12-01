"""
Monitor de sincronización entre la pista de audio principal y la pista de
traducción (doblaje) dentro de la misma señal OTT.

Como las pistas tienen idiomas distintos, NO se puede correlacionar la
forma de onda directamente. La estrategia:

    1. Demultiplexar y decodificar las dos pistas de audio en paralelo.
    2. Convertir a mono y resamplear a una SR común si difieren.
    3. Calcular la envolvente de energía RMS de cada pista (frames de ~20 ms).
    4. Aplicar correlación cruzada normalizada entre las envolventes.
    5. El lag del pico de correlación = offset entre pistas (en ms).
    6. Si el offset estable supera el umbral, emitir alerta.

Esto funciona porque, aunque el contenido lingüístico difiere, los
patrones de actividad de habla / pausa / énfasis se alinean en un
doblaje bien producido.

Requisitos:
    pip install av numpy scipy
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import av
import numpy as np
from scipy.signal import correlate

logger = logging.getLogger(__name__)


@dataclass
class TranslationSyncEvent:
    timestamp: float
    offset_ms: float        # +: traducción atrasada | -: adelantada
    confidence: float       # 0..1
    severity: str           # 'warning' o 'critical'
    message: str


class TranslationSyncMonitor:
    """
    Monitor de sincronización audio principal <-> audio de traducción.

    Uso típico:
        mon = TranslationSyncMonitor(
            "stream.mp4",
            primary_audio_index=0,
            translation_audio_index=1,
            on_desync=lambda e: print(e.message),
        )
        mon.start()
        ...
        mon.stop()
    """

    def __init__(
        self,
        source: str,
        primary_audio_index: int = 0,
        translation_audio_index: int = 1,
        analysis_window_sec: float = 6.0,
        envelope_hop_ms: float = 20.0,
        target_sample_rate: int = 16000,
        max_search_ms: float = 1500.0,
        warning_threshold_ms: float = 80.0,
        critical_threshold_ms: float = 200.0,
        min_confidence: float = 0.35,
        on_desync: Optional[Callable[[TranslationSyncEvent], None]] = None,
        open_options: Optional[dict] = None,
    ):
        """
        Args:
            source: ruta o URL del stream con >=2 pistas de audio.
            primary_audio_index: índice (entre las pistas de audio) del original.
            translation_audio_index: índice de la pista de traducción.
            analysis_window_sec: cada cuánto se recalcula el offset.
            envelope_hop_ms: resolución temporal de la envolvente (~granularidad).
            target_sample_rate: SR común al que se resamplea (mono).
            max_search_ms: rango máximo de búsqueda de offset (±).
            warning_threshold_ms / critical_threshold_ms: umbrales de alerta.
            min_confidence: mínimo del pico de correlación para emitir alerta.
            on_desync: callback con TranslationSyncEvent.
            open_options: opciones extra para av.open.
        """
        self.source = source
        self.primary_idx = primary_audio_index
        self.translation_idx = translation_audio_index
        self.analysis_window_sec = analysis_window_sec
        self.envelope_hop_ms = envelope_hop_ms
        self.target_sr = target_sample_rate
        self.max_search_ms = max_search_ms
        self.warning_threshold_ms = warning_threshold_ms
        self.critical_threshold_ms = critical_threshold_ms
        self.min_confidence = min_confidence
        self.on_desync = on_desync or self._default_handler
        self.open_options = open_options or {}

        self._buf_primary: List[np.ndarray] = []
        self._buf_translation: List[np.ndarray] = []
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ API

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run, name="TranslationSyncMonitor", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=timeout)
            self._thread = None

    # -------------------------------------------------------------- internos

    @staticmethod
    def _default_handler(event: TranslationSyncEvent) -> None:
        logger.warning("[%s] %s", event.severity.upper(), event.message)

    def _envelope(self, samples: np.ndarray) -> np.ndarray:
        """Envolvente RMS por frames de envelope_hop_ms."""
        hop = max(1, int(self.target_sr * self.envelope_hop_ms / 1000.0))
        n = len(samples) // hop
        if n == 0:
            return np.zeros(0, dtype=np.float32)
        trimmed = samples[: n * hop].reshape(n, hop)
        env = np.sqrt(np.mean(trimmed.astype(np.float32) ** 2, axis=1) + 1e-10)
        m = env.max()
        if m > 0:
            env = env / m
        return env

    def _estimate_offset(self) -> Tuple[float, float]:
        """
        Calcula offset (ms) de la traducción respecto al original y la
        confianza del estimado (0..1). Offset positivo = traducción atrasada.
        """
        with self._lock:
            if not self._buf_primary or not self._buf_translation:
                return 0.0, 0.0
            primary = np.concatenate(self._buf_primary)
            translation = np.concatenate(self._buf_translation)

        n = min(len(primary), len(translation))
        # mínimo 2 segundos para que la correlación tenga sentido
        if n < self.target_sr * 2:
            return 0.0, 0.0
        primary = primary[:n]
        translation = translation[:n]

        env_p = self._envelope(primary)
        env_t = self._envelope(translation)
        m = min(len(env_p), len(env_t))
        if m < 10:
            return 0.0, 0.0
        env_p = env_p[:m] - env_p[:m].mean()
        env_t = env_t[:m] - env_t[:m].mean()

        # Correlación cruzada normalizada
        denom = np.linalg.norm(env_p) * np.linalg.norm(env_t)
        if denom < 1e-9:
            return 0.0, 0.0
        corr = correlate(env_t, env_p, mode="full") / denom
        lags = np.arange(-len(env_p) + 1, len(env_t))

        # Restringir búsqueda al rango ±max_search_ms
        max_lag = int(self.max_search_ms / self.envelope_hop_ms)
        center = len(corr) // 2
        lo = max(0, center - max_lag)
        hi = min(len(corr), center + max_lag + 1)
        search = corr[lo:hi]
        search_lags = lags[lo:hi]
        if len(search) == 0:
            return 0.0, 0.0

        peak_idx = int(np.argmax(search))
        peak_value = float(search[peak_idx])
        # Confianza = pico relativo al RMS de la zona buscada
        rms = float(np.sqrt(np.mean(search ** 2)) + 1e-10)
        confidence = max(0.0, min(1.0, (peak_value - rms) / (1.0 - rms + 1e-10)))

        offset_ms = float(search_lags[peak_idx]) * self.envelope_hop_ms
        return offset_ms, confidence

    def _emit_if_desync(self, offset_ms: float, confidence: float) -> None:
        if confidence < self.min_confidence:
            return
        abs_o = abs(offset_ms)
        if abs_o < self.warning_threshold_ms:
            return

        severity = "critical" if abs_o >= self.critical_threshold_ms else "warning"
        direction = "atrasada" if offset_ms > 0 else "adelantada"
        msg = (
            f"Traducción {direction} {abs_o:.0f} ms respecto al audio "
            f"original (confianza {confidence:.0%})"
        )
        event = TranslationSyncEvent(
            timestamp=time.time(),
            offset_ms=offset_ms,
            confidence=confidence,
            severity=severity,
            message=msg,
        )
        try:
            self.on_desync(event)
        except Exception:
            logger.exception("Error ejecutando callback on_desync")

    def _decode_to_mono(self, frame: av.AudioFrame, resampler) -> np.ndarray:
        """Convierte un AudioFrame a mono float32 al sample rate objetivo."""
        try:
            resampled_frames = resampler.resample(frame)
        except Exception:
            return np.zeros(0, dtype=np.float32)
        out = []
        for rf in resampled_frames:
            arr = rf.to_ndarray()  # shape (channels, n) o (1, n) ya mono
            if arr.ndim > 1:
                arr = arr.mean(axis=0)
            out.append(arr.astype(np.float32))
        if not out:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(out)

    def _run(self) -> None:
        try:
            container = av.open(self.source, options=self.open_options, timeout=10)
        except av.AVError as e:
            logger.error("No se pudo abrir el stream %s: %s", self.source, e)
            self._running = False
            return

        try:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if len(audio_streams) < 2:
                logger.error(
                    "Se requieren al menos 2 pistas de audio (encontradas: %d)",
                    len(audio_streams),
                )
                return
            if max(self.primary_idx, self.translation_idx) >= len(audio_streams):
                logger.error("Índices de pista de audio fuera de rango")
                return

            primary_stream = audio_streams[self.primary_idx]
            translation_stream = audio_streams[self.translation_idx]

            # Resamplers a mono float32 @ target_sr
            resampler_p = av.AudioResampler(
                format="flt", layout="mono", rate=self.target_sr
            )
            resampler_t = av.AudioResampler(
                format="flt", layout="mono", rate=self.target_sr
            )

            next_analysis = time.time() + self.analysis_window_sec

            for frame in container.decode(primary_stream, translation_stream):
                if not self._running:
                    break

                # frame.stream.index identifica la pista origen
                if frame.stream.index == primary_stream.index:
                    samples = self._decode_to_mono(frame, resampler_p)
                    target = self._buf_primary
                else:
                    samples = self._decode_to_mono(frame, resampler_t)
                    target = self._buf_translation

                if samples.size:
                    with self._lock:
                        target.append(samples)

                # Análisis periódico
                if time.time() >= next_analysis:
                    offset_ms, confidence = self._estimate_offset()
                    self._emit_if_desync(offset_ms, confidence)
                    # Mantener sólo la última ventana para no crecer indefinidamente
                    with self._lock:
                        if self._buf_primary:
                            self._buf_primary = [self._buf_primary[-1]]
                        if self._buf_translation:
                            self._buf_translation = [self._buf_translation[-1]]
                    next_analysis = time.time() + self.analysis_window_sec
        except av.AVError as e:
            logger.error("Error leyendo el stream: %s", e)
        finally:
            container.close()
            self._running = False
