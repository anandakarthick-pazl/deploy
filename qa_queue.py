"""RabbitMQ plumbing for Playwright test runs.

The panel publishes {"run_id": N} to the durable queue `packwork.test_runs`
on the `packwork` vhost; qa_worker.py (packwork-test-worker.service) consumes
it. The connection string is AMQP_URL in /etc/packwork-deploy.env.
"""

import json
import os

import pika

QUEUE = "packwork.test_runs"


def connection_params(heartbeat: int | None = None) -> pika.URLParameters:
    url = os.getenv("AMQP_URL")
    if not url:
        raise RuntimeError("AMQP_URL is not set in /etc/packwork-deploy.env")
    params = pika.URLParameters(url)
    params.socket_timeout = 5
    params.blocked_connection_timeout = 10
    if heartbeat is not None:
        params.heartbeat = heartbeat
    return params


def declare(channel) -> None:
    channel.queue_declare(queue=QUEUE, durable=True)


def publish_run(run_id: int) -> None:
    """Queue a run. Raises if RabbitMQ is unreachable or refuses the message."""
    conn = pika.BlockingConnection(connection_params())
    try:
        ch = conn.channel()
        declare(ch)
        ch.confirm_delivery()
        ch.basic_publish(
            exchange="",
            routing_key=QUEUE,
            body=json.dumps({"run_id": run_id}),
            properties=pika.BasicProperties(delivery_mode=2, content_type="application/json"),
            mandatory=True,
        )
    finally:
        conn.close()
