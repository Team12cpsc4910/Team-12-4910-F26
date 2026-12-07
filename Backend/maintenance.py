import logging
import os
import sys

from database import get_db_connection
from routes.rewards import refresh_catalog
from fulfillment import submit_order, FulfillmentError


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
                SELECT redemption_id
                FROM RewardRedemption
                WHERE status IN ('Requested', 'Submitting')
                  AND redeemed_at <=
                      NOW() - INTERVAL 15 MINUTE
                ORDER BY redemption_id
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
        os.getenv('FULFILLMENT_URL')
        and os.getenv('FULFILLMENT_TOKEN')
    ):

        for order in orders:

            try:
                submit_order(order['redemption_id'])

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


if __name__ == '__main__':
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(message)s'
    )

    run(catalog_only='--catalog-only' in sys.argv)
