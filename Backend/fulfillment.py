import json
import os

from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from database import get_db_connection


class FulfillmentError(ValueError):
    pass


def submit_order(redemption_id, sponsor_id=None):

    url = os.getenv('FULFILLMENT_URL', '')
    token = os.getenv('FULFILLMENT_TOKEN', '')

    if urlsplit(url).scheme != 'https' or not token:
        raise FulfillmentError(
            'Third-party ordering service is not configured.'
        )

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:

            cur.execute("""
                SELECT
                    r.redemption_id,
                    r.sponsor_id,
                    r.driver_id,
                    r.status,
                    r.product_name,
                    r.points_spent,
                    p.ggdeals_slug
                FROM RewardRedemption r
                JOIN ProductCatalog p
                    ON p.product_id = r.product_id
                WHERE r.redemption_id = %s
                FOR UPDATE
            """, (redemption_id,))

            order = cur.fetchone()

            if not order or (
                sponsor_id is not None
                and order['sponsor_id'] != sponsor_id
            ):
                raise FulfillmentError('Order not found.')

            if order['status'] not in (
                'Requested',
                'Submitting'
            ):
                return order['status']

            if not order['ggdeals_slug']:
                raise FulfillmentError(
                    'Order has no provider product reference.'
                )

            cur.execute("""
                UPDATE RewardRedemption
                SET status = 'Submitting'
                WHERE redemption_id = %s
            """, (redemption_id,))

        conn.commit()

        payload = {
            key: order[key]
            for key in (
                'redemption_id',
                'sponsor_id',
                'driver_id',
                'product_name',
                'ggdeals_slug',
                'points_spent'
            )
        }

        req = Request(
            url,
            data=json.dumps(payload).encode(),
            headers={
                'Content-Type': 'application/json',
                'Authorization': 'Bearer ' + token,
                'Idempotency-Key':
                    'team12-order-' + str(redemption_id)
            },
            method='POST'
        )

        try:
            with urlopen(req, timeout=10) as response:
                result = json.load(response)

            if (
                not isinstance(result, dict)
                or result.get('accepted') is not True
                or not result.get('provider_order_id')
            ):
                raise ValueError(
                    'Provider did not confirm acceptance.'
                )

        except (OSError, ValueError) as exc:
            raise FulfillmentError(
                'Provider acceptance could not be verified.'
            ) from exc

        status = (
            'Fulfilled'
            if result.get('delivered') is True
            else 'Submitted'
        )

        with conn.cursor() as cur:

            cur.execute("""
                UPDATE RewardRedemption
                SET
                    status = %s,
                    provider_order_id = %s,
                    fulfilled_at = CASE
                        WHEN %s = 'Fulfilled'
                        THEN CURRENT_TIMESTAMP
                        ELSE NULL
                    END
                WHERE redemption_id = %s
                  AND status = 'Submitting'
            """, (
                status,
                str(result['provider_order_id'])[:255],
                status,
                redemption_id
            ))

        conn.commit()

        return status

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
