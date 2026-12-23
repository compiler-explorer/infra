from __future__ import annotations

import datetime
import os

import boto3

from lib.cli import cli

DAYS_COUNTED = 30


def library_usage_query(today: datetime.date) -> str:
    """Count compilations per library over the last DAYS_COUNTED days, from the stats the site itself records."""
    since = today - datetime.timedelta(days=DAYS_COUNTED)
    # Partitions are UTC days, with months counted from 0. Whole months here; the time comparison trims the rest.
    days = [since + datetime.timedelta(days=day) for day in range(DAYS_COUNTED + 1)]
    months = " or ".join(
        f"(year={year} and month={month - 1})" for year, month in sorted({(day.year, day.month) for day in days})
    )
    return f"""
        SELECT count(*) as times_used, substr(min(time), 1, 10) as first_used, substr(max(time), 1, 10) as last_used,
               split_part(library, '/', 1) as library, split_part(library, '/', 2) as library_version
        FROM compile_stats CROSS JOIN UNNEST(libraries) AS t(library)
        WHERE ({months}) and time >= '{since.isoformat()}'
        GROUP BY split_part(library, '/', 1), split_part(library, '/', 2)
        ORDER BY count(*) DESC"""


@cli.group()
def library_stats():
    """Library stats things"""


@library_stats.command(name="update")
def library_stats_update():
    """Queries Athena for Library statistics and updates the public CSV."""
    client = boto3.client("athena")

    response = client.start_query_execution(
        QueryString=library_usage_query(datetime.date.today()),
        QueryExecutionContext={"Database": "default"},
        WorkGroup="primary",
    )

    query_execution_id = response["QueryExecutionId"]

    status = "QUEUED"
    while status in ["QUEUED", "RUNNING"]:
        response = client.get_query_execution(QueryExecutionId=query_execution_id)
        status = response["QueryExecution"]["Status"]["State"]

    if status == "SUCCEEDED":
        query_csv_url = response["QueryExecution"]["ResultConfiguration"]["OutputLocation"]
        query_meta_url = f"{query_csv_url}.metadata"
        library_usage_csv_url = "s3://compiler-explorer/public/library_usage.csv"

        os.system(f'aws s3 cp --acl public-read "{query_csv_url}" "{library_usage_csv_url}"')
        os.system(f'aws s3 rm "{query_meta_url}"')
        os.system(f'aws s3 rm "{query_csv_url}"')

        print("Ok")
    else:
        print(status)
