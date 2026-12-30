CREATE TABLE orders (
    order_id VARCHAR(20) PRIMARY KEY,

    customer_name VARCHAR(100) NOT NULL,
    phone_last4 CHAR(4) NOT NULL
        CHECK (phone_last4 ~ '^[0-9]{4}$'),

    item TEXT NOT NULL,
    order_value NUMERIC(10, 2) NOT NULL
        CHECK (order_value >= 0),

    payment_method VARCHAR(10) NOT NULL
        CHECK (payment_method IN ('Prepaid', 'COD')),

    status VARCHAR(30) NOT NULL
        CHECK (
            status IN (
                'Processing',
                'Shipped',
                'Out for Delivery',
                'Delivered',
                'Cancelled'
            )
        ),

    courier VARCHAR(50),
    tracking_number VARCHAR(50),
    expected_delivery_note TEXT,
    delivered_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


INSERT INTO orders (
    order_id,
    customer_name,
    phone_last4,
    item,
    order_value,
    payment_method,
    status,
    courier,
    tracking_number,
    expected_delivery_note,
    delivered_at
)
VALUES
(
    'ORD-101', 'Priya Sharma', '4321',
    'Vitamin C Serum (30ml)', 699, 'Prepaid',
    'Out for Delivery', 'BlueDart', 'BD-982103',
    'Expected by 6 PM today.', NULL
),
(
    'ORD-102', 'Rahul Verma', '8890',
    'Hydrating Sunscreen SPF 50', 499, 'Prepaid',
    'Delivered', 'Delhivery', 'DL-441029',
    'Delivered 14 days ago.', NOW() - INTERVAL '14 days'
),
(
    'ORD-103', 'Ananya Patel', '1177',
    'Green Tea Face Wash + Toner', 850, 'COD',
    'Processing', NULL, NULL,
    'Ordered 3 hours ago.', NULL
),
(
    'ORD-104', 'Karan Mehta', '5602',
    'Night Repair Cream', 1250, 'Prepaid',
    'Delivered', 'BlueDart', 'BD-982377',
    'Delivered 3 days ago.', NOW() - INTERVAL '3 days'
),
(
    'ORD-105', 'Sneha Iyer', '7345',
    'Skincare Gift Box', 2799, 'Prepaid',
    'Shipped', 'Delhivery', 'DL-441506',
    'Expected in 2 days.', NULL
),
(
    'ORD-106', 'Imran Khan', '2468',
    'Rose Toner (glass bottle)', 450, 'COD',
    'Delivered', 'BlueDart', 'BD-982410',
    'Delivered yesterday.', NOW() - INTERVAL '1 day'
)
ON CONFLICT (order_id) DO NOTHING;