import os
import json
import base64

from decimal import Decimal
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from database import get_db_connection


class FulfillmentError(ValueError):
    pass


def easypost_request(path, payload=None):
    key = os.getenv('EASYPOST_API_KEY', '')

    if not key or os.getenv('EASYPOST_MODE') != 'test':
        raise FulfillmentError(
            'EasyPost test mode is not configured.'
        )

    auth = base64.b64encode(
        f'{key}:'.encode()
    ).decode()

    request = Request(
        'https://api.easypost.com/v2' + path,
        data=json.dumps(payload).encode()
        if payload is not None else None,
        headers={
            'Authorization': 'Basic ' + auth,
            'Content-Type': 'application/json'
        },
        method='POST' if payload is not None else 'GET'
    )

    try:
        with urlopen(request, timeout=30) as response:
            result = json.load(response)

    except HTTPError as exc:
        raise FulfillmentError(
            f'EasyPost returned HTTP {exc.code}.'
        ) from exc

    except (OSError, ValueError) as exc:
        raise FulfillmentError(
            'Unable to communicate with EasyPost.'
        ) from exc

    if result.get('mode') != 'test':
        raise FulfillmentError(
            'Production shipping is not permitted.'
        )

    return result


def create_shipment(redemption_id):
    return easypost_request('/shipments', {
        'shipment': {
            'reference': f'team12-order-{redemption_id}',

            'to_address': {
                'name': 'Test Driver',
                'street1': '179 N Harbor Dr',
                'city': 'Redondo Beach',
                'state': 'CA',
                'zip': '90277',
                'country': 'US'
            },

            'from_address': {
                'name': 'Good Driver Incentive',
                'street1': '417 Montgomery Street',
                'city': 'San Francisco',
                'state': 'CA',
                'zip': '94104',
                'country': 'US'
            },

            'parcel': {
                'length': 10,
                'width': 8,
                'height': 4,
                'weight': 16
            }
        }
    })


def submit_order(redemption_id, sponsor_id=None):
    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT redemption_id, sponsor_id, status,
                       provider_order_id, provider_name
                FROM RewardRedemption
                WHERE redemption_id = %s
                FOR UPDATE
            """, (redemption_id,))

            order = cur.fetchone()

            if not order or (
                sponsor_id is not None
                and order['sponsor_id'] != sponsor_id
            ):
                raise FulfillmentError('Order not found.')

            if order['status'] not in (
                'Requested', 'Submitting'
            ):
                return order['status']

            shipment_id = order['provider_order_id']

            if shipment_id:
                if order['provider_name'] != 'EasyPost (test)':
                    raise FulfillmentError(
                        'Order belongs to another provider.'
                    )
            else:
                shipment = create_shipment(redemption_id)
                shipment_id = shipment['id']

            cur.execute("""
                UPDATE RewardRedemption
                SET status = 'Submitting',
                    provider_name = 'EasyPost (test)',
                    provider_order_id = %s
                WHERE redemption_id = %s
            """, (shipment_id, redemption_id))

        conn.commit()

        with conn.cursor() as cur:
            cur.execute("""
                SELECT status, provider_order_id
                FROM RewardRedemption
                WHERE redemption_id = %s
                FOR UPDATE
            """, (redemption_id,))

            order = cur.fetchone()

            if order['status'] != 'Submitting':
                return order['status']

            shipment = easypost_request(
                '/shipments/' + order['provider_order_id']
            )

            if not shipment.get('tracking_code'):
                rates = shipment.get('rates', [])

                if not rates:
                    raise FulfillmentError(
                        'No shipping rates available.'
                    )

                rate = min(
                    rates,
                    key=lambda r: Decimal(r['rate'])
                )

                shipment = easypost_request(
                    '/shipments/' + shipment['id'] + '/buy',
                    {'rate': {'id': rate['id']}}
                )

            tracking_number = shipment.get('tracking_code')

            if not tracking_number:
                raise FulfillmentError(
                    'EasyPost did not return a tracking number.'
                )

            cur.execute("""
                UPDATE RewardRedemption
                SET status = 'Submitted',
                    tracking_number = %s
                WHERE redemption_id = %s
                  AND status = 'Submitting'
            """, (tracking_number, redemption_id))

        conn.commit()

        return 'Submitted'

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

def refresh_shipping_status(redemption_id):
    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT status, provider_order_id
                FROM RewardRedemption
                WHERE redemption_id = %s
                  AND provider_name = 'EasyPost (test)'
                  AND status IN ('Submitted', 'Shipped')
            """, (redemption_id,))

            order = cur.fetchone()

            if not order or not order['provider_order_id']:
                return None

            shipment = easypost_request(
                '/shipments/' + order['provider_order_id']
            )

            tracker = shipment.get('tracker') or {}

            shipping_status = (
                tracker.get('status')
                or shipment.get('status')
                or 'unknown'
            )

            if shipping_status == 'delivered':
                cur.execute("""
                    UPDATE RewardRedemption
                    SET status = 'Fulfilled',
                        fulfilled_at = CURRENT_TIMESTAMP
                    WHERE redemption_id = %s
                      AND status IN ('Submitted', 'Shipped')
                """, (redemption_id,))

            elif shipping_status in (
                'in_transit', 'out_for_delivery'
            ):
                cur.execute("""
                    UPDATE RewardRedemption
                    SET status = 'Shipped',
                        shipped_at = COALESCE(
                            shipped_at, CURRENT_TIMESTAMP
                        )
                    WHERE redemption_id = %s
                      AND status = 'Submitted'
                """, (redemption_id,))

        conn.commit()
        return shipping_status

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
