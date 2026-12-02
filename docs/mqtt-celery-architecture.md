# MQTT and Celery Queue Architecture

```mermaid
flowchart LR
    Broker[MQTT broker<br/>Mosquitto :1883]

    subgraph Q1[Queue 1: business and recovery messages]
        Listener1[Celery listener worker<br/>root-mqtt-queue1]
        Queue1[(RabbitMQ queue1)]
        MQTT1[mqtt_client1]
        ProcessQueue1[(RabbitMQ queue1_processing)]
        Processor1[Celery processing worker<br/>root-mqtt-queue1-processing]
        Tasks1[SupplyTime<br/>Load / loadRuntime recovery<br/>consumption / hourly and daily recovery<br/>FIREALARM]
    end

    subgraph Q2[Queue 2: LoadData only]
        Listener2[Celery listener worker<br/>root-mqtt-queue2]
        Queue2[(RabbitMQ queue2)]
        MQTT2[mqtt_client2]
        ProcessQueue2[(RabbitMQ queue2_processing)]
        Processor2[Celery processing worker<br/>root-mqtt-queue2-processing]
        Tasks2[process_load_data_message]
    end

    Database[(PostgreSQL warehouse)]

    Queue1 --> MQTT1
    MQTT1 --> Listener1
    Broker --> Listener1
    Listener1 --> ProcessQueue1
    ProcessQueue1 --> Processor1
    Processor1 --> Tasks1
    Tasks1 --> Database

    Queue2 --> MQTT2
    MQTT2 --> Listener2
    Broker --> Listener2
    Listener2 --> ProcessQueue2
    ProcessQueue2 --> Processor2
    Processor2 --> Tasks2
    Tasks2 --> Database
```

## New or unknown topics (since 2026-12-02)

Each listener subscribes only to the message types it handles
(`/Acclivate/iOmniControl/+/+/in/<type>/#` for consumption, FIREALARM, load,
SupplyTime, recovery; LoadData on queue 2). A topic of any other type is not
delivered to them, so it cannot crash anything, but before 2026-12-02 it was
also lost without a trace.

| Topic | What happens |
|---|---|
| Known type, known subtype | Processed as usual |
| `recovery/<new subtype>` | Queue 1 logs "Ignoring queue1 message without a processing handler" |
| New type (e.g. `.../in/temperature/state`, `.../in/consumption_v2/x`) | **New topic watcher** logs it, nothing else |
| Not in the gateway format (e.g. `.../out/...`, too few parts) | New topic watcher logs it (queue 1 also logs "malformed" when it matches a subscription) |

**New topic watcher** (`wareApp/mqtt/new_topics.py`): one more Paho client, started
inside the queue 1 listener process. It subscribes to `/Acclivate/iOmniControl/#`
(QoS 0, clean session, client id `MQTT_NEW_TOPIC_CLIENT_ID`, default
`server_paho_new_topics`) and writes a WARNING to the queue 1 listener log:

```
New MQTT topic (no handler, ignored) - first time: topic=/Acclivate/iOmniControl/999/test_gw/in/newTopicTest/state payload={"hello": "new topic test", "value": 42}
```

- Stores nothing and queues nothing; errors in it are logged and never stop it.
- Each kind (type/subtype, any site or gateway) is logged at once the first time,
  then at most once every 10 minutes with "+N more of this kind".
- Payload is cut at 1,000 characters.
- Off with `MQTT_NEW_TOPIC_WATCHER=False` in `.env` (restart the queue 1 listener).
- Find them: `grep "New MQTT topic" celerylogs1/celery_logs_of_server.log`.

When a new topic should be handled, add its type to `QUEUE_ONE_MESSAGE_TYPES`
(`wareApp/mqtt/routing.py`) and a handler in `wareApp/mqtt/registry.py`; the
watcher then skips it.

## Listener Health

Each listener worker must remain a RabbitMQ consumer for `queue1` or `queue2`.
Each processing worker must remain a consumer for `queue1_processing` or
`queue2_processing`. A systemd unit reporting `active` alone does not establish
that its Celery worker is connected to RabbitMQ.
