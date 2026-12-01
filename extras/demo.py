"""
Ejemplo de uso de los monitores de sincronización para señales OTT.

Lanza ambos monitores en paralelo sobre la misma fuente y muestra alertas
en consola cuando se detecte desincronización.
"""

import logging
import time

from av_sync_monitor import AVSyncMonitor, SyncEvent
from translation_sync_monitor import TranslationSyncMonitor, TranslationSyncEvent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


# --- Callbacks: aquí integras con tu sistema (UI, base de datos, alertas) ---

def on_av_desync(event: SyncEvent) -> None:
    print(
        f"[A/V {event.severity.upper()}] drift={event.drift_ms:+.1f} ms "
        f"-> {event.message}"
    )
    # Aquí podrías: guardar en DB, enviar webhook, mostrar en UI, etc.


def on_translation_desync(event: TranslationSyncEvent) -> None:
    print(
        f"[TRAD {event.severity.upper()}] offset={event.offset_ms:+.0f} ms "
        f"conf={event.confidence:.0%} -> {event.message}"
    )


def main():
    # Ejemplos de fuentes válidas:
    #   "https://cdn.example.com/playlist.m3u8"   (HLS)
    #   "https://cdn.example.com/manifest.mpd"    (DASH)
    #   "rtmp://server/app/stream"                (RTMP)
    #   "udp://@239.0.0.1:5000"                   (multicast)
    #   "/ruta/a/archivo.mp4"                     (archivo local)
    source = "ruta/al/stream_o_archivo.mp4"

    # Monitor A/V (lip-sync)
    av_monitor = AVSyncMonitor(
        source=source,
        warning_threshold_ms=40.0,    # ITU-R BT.1359
        critical_threshold_ms=100.0,
        on_desync=on_av_desync,
        # Para HLS con headers, p.ej.:
        # open_options={"headers": "Authorization: Bearer xxx\r\n"},
    )

    # Monitor traducción
    tr_monitor = TranslationSyncMonitor(
        source=source,
        primary_audio_index=0,        # ajusta según tu stream
        translation_audio_index=1,
        warning_threshold_ms=80.0,
        critical_threshold_ms=200.0,
        on_desync=on_translation_desync,
    )

    av_monitor.start()
    tr_monitor.start()

    try:
        # Mantener vivo y, opcionalmente, mostrar drift instantáneo
        while True:
            time.sleep(5)
            d = av_monitor.current_drift_ms()
            if d is not None:
                print(f"... drift A/V actual: {d:+.1f} ms")
    except KeyboardInterrupt:
        print("Deteniendo monitores...")
    finally:
        av_monitor.stop()
        tr_monitor.stop()


if __name__ == "__main__":
    main()
