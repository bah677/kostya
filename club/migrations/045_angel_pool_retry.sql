ALTER TABLE orders ADD COLUMN IF NOT EXISTS angel_pool_retry_at timestamptz;
CREATE INDEX IF NOT EXISTS idx_orders_angel_pool_retry ON orders (angel_pool_retry_at)
    WHERE is_angel_pool AND status = 'paid' AND angel_pool_retry_at IS NOT NULL;

UPDATE orders SET angel_pool_retry_at = now()
WHERE is_angel_pool AND status = 'pending' AND angel_pool_retry_at IS NULL;
