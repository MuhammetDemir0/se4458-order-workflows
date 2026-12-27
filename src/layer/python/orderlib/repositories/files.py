"""S3: incoming order files and the outbox of the simulated e-mails."""

import json

from botocore.exceptions import ClientError

from orderlib import aws
from orderlib.errors import OrderFileNotFoundError
from orderlib.repositories._dynamo import translate_errors


class S3OrderFileStore:
    def read(self, bucket, key, max_bytes):
        with translate_errors():
            try:
                obj = aws.s3().get_object(Bucket=bucket, Key=key)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                    raise OrderFileNotFoundError(f"s3://{bucket}/{key} does not exist") from exc
                raise
            if obj["ContentLength"] > max_bytes:
                return None
            return obj["Body"].read()


class S3NotificationOutbox:
    """The key is deterministic, so a retry overwrites the message instead of sending two."""

    def send(self, order_id, status, message):
        key = f"{aws.env('NOTIFICATION_PREFIX')}{order_id}/{status}.json"
        with translate_errors():
            aws.s3().put_object(
                Bucket=aws.env("ORDER_BUCKET"),
                Key=key,
                Body=json.dumps(message, indent=2).encode("utf-8"),
                ContentType="application/json",
            )
        return key
