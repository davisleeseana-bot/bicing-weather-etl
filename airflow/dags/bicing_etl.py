"""
Bicing & Weather ETL pipeline - Airflow DAG
-------------------------------------------
Runs every stage in its own Docker container, in this order:

    extract_bicing ─┐
                    ├─> transform_silver ─> transform_gold ─> load
    extract_weather ┘

Stages whose container is not ready yet (Member 2's work) are placeholders
(EmptyOperator). When a container is ready, remove its name from PLACEHOLDERS.
"""
import os
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.empty import EmptyOperator
from airflow.providers.docker.operators.docker import DockerOperator
from docker.types import Mount

# Absolute path of the project folder on the host (your Mac), passed in by docker-compose.
HOST_PROJECT_DIR = os.environ["HOST_PROJECT_DIR"]

# Container image (and version) for each stage - must match docker-compose.yml
IMAGES = {
    "extract_bicing": "bicing-etl/extract-bicing:0.1.1",
    "extract_weather": "bicing-etl/extract-weather:0.1.0",
    "transform_silver": "bicing-etl/transform-silver:0.1.0",
    "transform_gold": "bicing-etl/transform-gold:0.1.0",
    "load": "bicing-etl/load:0.1.0",
}
PLACEHOLDERS = {"transform_silver", "transform_gold", "load"}   # not built yet

# Settings passed to every container
PIPELINE_ENV = {
    "START_DATE": os.getenv("START_DATE", "2026-09-01"),
    "END_DATE": os.getenv("END_DATE", "2026-10-31"),
    "DATA_DIR": "/data",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_USER": os.getenv("POSTGRES_USER", ""),
    "POSTGRES_PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
    "POSTGRES_DB": os.getenv("POSTGRES_DB", ""),
    "RUN_ID": "{{ run_id }}",          # lets Silver/Gold record which run produced each row
}

default_args = {
    "owner": "member1",
    "retries": 2,                       # Airflow-level retries, on top of the scripts' own retries
    "retry_delay": timedelta(minutes=1),
}


def stage(task_id: str):
    if task_id in PLACEHOLDERS:
        return EmptyOperator(task_id=task_id)
    return DockerOperator(
        task_id=task_id,
        image=IMAGES[task_id],
        docker_url="tcp://docker-proxy:2375",   # talks to Docker through the socket proxy
        api_version="auto",                     # match whatever Docker version is installed
        network_mode="bicing-etl_default",      # same network as postgres
        mounts=[Mount(source=f"{HOST_PROJECT_DIR}/data", target="/data", type="bind")],
        environment=PIPELINE_ENV,
        auto_remove="success",                  # delete the container when it succeeds
        mount_tmp_dir=False,
    )


with DAG(
    dag_id="bicing_weather_etl",
    description="Extract -> Transform -> Load for Bicing availability and weather",
    start_date=datetime(2026, 9, 1),
    schedule="@monthly",                # new Bicing files are published once a month
    catchup=False,
    default_args=default_args,
    tags=["bicing", "etl"],
) as dag:
    extract_bicing = stage("extract_bicing")
    extract_weather = stage("extract_weather")
    transform_silver = stage("transform_silver")
    transform_gold = stage("transform_gold")
    load = stage("load")

    [extract_bicing, extract_weather] >> transform_silver >> transform_gold >> load
