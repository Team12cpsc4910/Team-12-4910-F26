import json
import os

from urllib.request import Request, urlopen
from urllib.error import URLError
from database import get_db_connection


SHIPPO_URL = "https://api.goshippo.com"


class FulfillmentError(ValueError):
    pass


def shippo_request(endpoint, data=None):

    token = os.getenv("SHIPPO_API_KEY", "").strip()

    if not token.startswith("shippo_test_"):
        raise FulfillmentError(
            "A Shippo test API key is required."
        )

    headers = {
        "Authorization": f"ShippoToken {token}",
        "Content-Type": "application/json"
    }

    body = None

    if data is not None:
        body = json.dumps(data).encode("utf-8")

    request = Request(
        SHIPPO_URL + endpoint,
        data=body,
        headers=headers,
        method="POST" if data is not None else "GET"
    )

    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)

    except (URLError, ValueError) as exc:
        raise FulfillmentError(
            "Unable to communicate with Shippo."
        ) from exc


def create_shipment(redemption_id):

    shipment = {
        "address_from": {
            "name": "Team 12 Demo Warehouse",
            "street1": "215 Clayton St.",
            "city": "San Francisco",
            "state": "CA",
            "zip": "94117",
            "country": "US"
        },
        "address_to": {
            "name": "Demo Driver",
            "street1": "965 Mission St.",
            "city": "San Francisco",
            "state": "CA",
            "zip": "94103",
            "country": "US"
        },
        "parcels": [
            {
                "length": "8",
                "width": "6",
                "height": "2",
                "distance_unit": "in",
                "weight": "1",
                "mass_unit": "lb"
            }
        ],
        "metadata": f"Team12 Order {redemption_id}",
        "async": False
    }

    return shippo_request("/shipments/", shipment)


def create_shipping_label(rate_id, redemption_id):

    return shippo_request(
        "/transactions/",
        {
            "rate": rate_id,
            "label_file_type": "PDF",
            "metadata": f"Team12 Order {redemption_id}",
            "async": False
        }
    )


def submit_order(redemption_id, sponsor_id=None):

    if not os.getenv(
        "SHIPPO_API_KEY", ""
    ).strip().startswith("shippo_test_"):
        raise FulfillmentError(
            "Shippo test key is not configured."
        )

    conn = get_db_connection()

    try:

        with conn.cursor() as cur:

            cur.execute("""
                SELECT redemption_id,
                       sponsor_id,
                       product_name,
                       status,
                       provider_order_id
                FROM RewardRedemption
                WHERE redemption_id = %s
                FOR UPDATE
            """, (redemption_id,))

            order = cur.fetchone()

            if not order:
                raise FulfillmentError("Order not found.")

            if (
                sponsor_id is not None
                and order["sponsor_id"] != sponsor_id
            ):
                raise FulfillmentError("Order not found.")

            if order["status"] != "Requested":
                return order["status"]

            cur.execute("""
                UPDATE RewardRedemption
                SET status = 'Submitting'
                WHERE redemption_id = %s
            """, (redemption_id,))

        conn.commit()

        shipment = create_shipment(redemption_id)

        rates = [
            rate for rate in shipment.get("rates", [])
            if rate.get("currency") == "USD"
            and rate.get("object_id")
            and rate.get("amount")
        ]

        if not rates:

            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE RewardRedemption
                    SET status = 'Requested'
                    WHERE redemption_id = %s
                      AND status = 'Submitting'
                """, (redemption_id,))

            conn.commit()

            raise FulfillmentError(
                "No shipping rates were available."
            )

        cheapest_rate = min(
            rates,
            key=lambda rate: float(rate["amount"])
        )

        transaction = create_shipping_label(
            cheapest_rate["object_id"],
            redemption_id
        )

        if transaction.get("status") != "SUCCESS":
            raise FulfillmentError(
                "Shippo did not confirm the shipping label."
            )

        if transaction.get("was_test") is not True:
            raise FulfillmentError(
                "Shippo did not confirm a test transaction."
            )

        with conn.cursor() as cur:

            cur.execute("""
                UPDATE RewardRedemption
                SET status = 'Submitted',
                    provider_order_id = %s,
                    tracking_number = %s,
                    tracking_url = %s,
                    shipping_label_url = %s,
                    shipping_carrier = %s
                WHERE redemption_id = %s
                  AND status = 'Submitting'
            """, (
                transaction["object_id"],
                transaction.get("tracking_number"),
                transaction.get("tracking_url_provider"),
                transaction.get("label_url"),
                cheapest_rate.get("provider"),
                redemption_id
            ))

        conn.commit()

        return "Submitted"

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def refresh_order_status(redemption_id):

    conn = get_db_connection()

    try:

        with conn.cursor() as cur:

            cur.execute("""
                SELECT provider_order_id
                FROM RewardRedemption
                WHERE redemption_id = %s
                  AND status = 'Submitted'
            """, (redemption_id,))

            order = cur.fetchone()

        if not order or not order["provider_order_id"]:
            return False

        transaction = shippo_request(
            f"/transactions/{order['provider_order_id']}/"
        )

        tracking_status = transaction.get("tracking_status")

        if isinstance(tracking_status, dict):
            tracking_status = tracking_status.get("status")

        if tracking_status != "DELIVERED":
            return False

        with conn.cursor() as cur:

            cur.execute("""
                UPDATE RewardRedemption
                SET status = 'Fulfilled',
                    fulfilled_at = CURRENT_TIMESTAMP
                WHERE redemption_id = %s
                  AND status = 'Submitted'
            """, (redemption_id,))

            changed = cur.rowcount == 1

        conn.commit()

        return changed

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
