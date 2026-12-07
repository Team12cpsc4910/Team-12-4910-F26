import logging
import os
import sys

from database import get_db_connection
from routes.rewards import refresh_catalog
from fulfillment import (
    submit_order,
    refresh_shipping_status,
    FulfillmentError
)


def run(catalog_only=False):

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:

            cur.execute("""
                SELECT DISTINCT sponsor_id
                FROM ProductCatalog
                WHERE ggdeals_slug IS NOT NULL
            """)

            sponsors = cur.fetchall()

            cur.execute("""
                SELECT r.redemption_id
                FROM RewardRedemption r
                JOIN ProductCatalog p
                    ON p.product_id = r.product_id
                WHERE r.status IN ('Requested', 'Submitting')
                  AND r.redeemed_at <=
                      NOW() - INTERVAL 15 MINUTE
                  AND p.ggdeals_slug IS NOT NULL
                  AND TRIM(p.ggdeals_slug) <> ''
                  AND (
                      r.provider_name IS NULL
                      OR r.provider_name = 'EasyPost (test)'
                  )
                ORDER BY r.redemption_id
                LIMIT 100
            """)

            orders = cur.fetchall()

    finally:
        conn.close()

    for sponsor in sponsors:

        try:
            updated = refresh_catalog(sponsor['sponsor_id'])

            logging.info(
                'Catalog refresh completed for sponsor %s: %s rows changed',
                sponsor['sponsor_id'],
                updated
            )

        except Exception:
            logging.error(
                'Catalog refresh failed for sponsor %s',
                sponsor['sponsor_id']
            )
    if catalog_only:
        return
        
    if (
        os.getenv('EASYPOST_API_KEY')
        and os.getenv('EASYPOST_MODE') == 'test'
    ):

        for order in orders:

            try:
                status = submit_order(order['redemption_id'])

                logging.info(
                    'EasyPost order %s: %s',
                    order['redemption_id'],
                    status
                )
            except FulfillmentError:
                logging.warning(
                    'Provider has not confirmed order %s',
                    order['redemption_id']
                )

            except Exception:
                logging.error(
                    'Order maintenance failed for %s',
                    order['redemption_id']
                )
        conn = get_db_connection()

        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT redemption_id
                    FROM RewardRedemption
                    WHERE provider_name = 'EasyPost (test)'
                      AND status IN ('Submitted', 'Shipped')
                      AND provider_order_id IS NOT NULL
                """)

                shipments = cur.fetchall()

        finally:
            conn.close()

        for shipment in shipments:
            try:
                status = refresh_shipping_status(
                    shipment['redemption_id']
                )

                logging.info(
                    'EasyPost tracking for order %s: %s',
                    shipment['redemption_id'],
                    status
                )

            except Exception:
                logging.exception(
                    'Tracking update failed for order %s',
                    shipment['redemption_id']
                )

if __name__ == '__main__':
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(message)s'
    )

    run(catalog_only='--catalog-only' in sys.argv)
