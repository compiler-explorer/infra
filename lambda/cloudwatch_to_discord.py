import json
import logging
import os

import requests

BASE_CW_URL = "https://console.aws.amazon.com/cloudwatch/home"
REGION = "us-east-1"
BASE_EC2_URL = f"https://{REGION}.console.aws.amazon.com/ec2/home?region={REGION}#InstanceDetails:instanceId="
logger = logging.getLogger()
logger.setLevel(logging.INFO)


def lambda_handler(event, _context):
    webhook_url = os.getenv("WEBHOOK_URL")
    for record in event.get("Records", []):
        discord_data = parse_sns_message(json.loads(record["Sns"]["Message"]))

        headers = {"content-type": "application/json"}
        logging.info(discord_data)
        response = requests.post(webhook_url, data=json.dumps(discord_data), headers=headers, timeout=30)

        logging.info("Discord response: %s", response.status_code)
        logging.info(response.content)


def parse_sns_message(sns_message):
    logging.info("sns message: %s", json.dumps(sns_message))
    description = ""
    title = "CloudWatch Alert!"
    is_alarm = sns_message.get("Trigger", None)
    if is_alarm:
        parsed_message = [
            dict(name="Description", value=sns_message["AlarmDescription"], inline=False),
            dict(name="Event", value=sns_message["NewStateReason"], inline=False),
        ]
        alarm_name = sns_message["AlarmName"]
        url = f"{BASE_CW_URL}?region={REGION}#alarmsV2:alarm/{alarm_name}?"
        description = f"A [cloudwatch alarm]({url}) has posted to the SNS notification channel"
        title = f"CloudWatch Alert - {alarm_name}!"
    elif (
        "anomalyId" in sns_message
        and sns_message.get("anomalyDetailsLink")
        and isinstance(sns_message.get("impact"), dict)
        and all(
            isinstance(sns_message["impact"].get(key), (int, float))
            for key in ("totalImpact", "totalExpectedSpend", "totalActualSpend")
        )
    ):
        impact = sns_message["impact"]
        service = sns_message.get("dimensionalValue") or "AWS"
        title = f"Cost anomaly: {service}, {impact['totalImpact']:.2f} USD over"
        description = f"[View cost anomaly]({sns_message['anomalyDetailsLink']})"
        parsed_message = [
            dict(name="Expected spend", value=f"{impact['totalExpectedSpend']:.2f} USD", inline=True),
            dict(name="Actual spend", value=f"{impact['totalActualSpend']:.2f} USD", inline=True),
        ]
    elif "ElbInstanceType" in sns_message:
        elb_type = sns_message["ElbInstanceType"]
        parsed_message = [
            dict(name="Environment", value=sns_message["Environment"], inline=False),
            dict(name="Description", value=sns_message["Cause"], inline=False),
            dict(name="Event", value=elb_type, inline=False),
        ]
        instance = sns_message["Instance"]
        url = f"{BASE_EC2_URL}{instance}"
        description = f"Instance [{instance}]({url}) was terminated with reason {elb_type}"
        title = f"CloudWatch Alert - {elb_type}!"
    else:
        logging.error("Unparsed message: %s", sns_message)
        parsed_message = [
            dict(name="Unrecognized notification keys", value=", ".join(sorted(sns_message))[:1024] or "(none)")
        ]
    discord_data = dict(
        username="AWS",
        avatar_url="https://a0.awsstatic.com/libra-css/images/logos/aws_logo_smile_1200x630.png",
        embeds=[dict(color=0xEE3333, title=title, description=description, fields=parsed_message)],
    )
    return discord_data


# if __name__ == "__main__":
#     # Use this to test; set your env var to the webhook endpoint to try.
#     msg = {}  # copy paste from tests maybe?
#     lambda_handler(dict(Records=[{'Sns': {'Message': json.dumps(msg)}}]), None)
