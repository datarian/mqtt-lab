import logging
import threading
import time

from mqtt_lab.db import create_db_connection
from mqtt_lab.subscriber import IngestStats, create_mqtt_subscriber, publish_stats

_STATS_EVERY_S = 60.0


def _publish_stats_forever(client, stats: IngestStats) -> None:
    while True:
        time.sleep(_STATS_EVERY_S)
        publish_stats(client, stats)  # paho's publish is thread-safe


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    db_connection = create_db_connection()
    stats = IngestStats()
    subscriber = create_mqtt_subscriber(conn=db_connection, stats=stats)
    # Daemon thread: publishes even when no uplinks arrive, ends with the process.
    threading.Thread(
        target=_publish_stats_forever, args=(subscriber, stats), daemon=True
    ).start()
    subscriber.loop_forever()


if __name__ == "__main__":
    main()
