CREATE TABLE users (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email text NOT NULL UNIQUE,
    name text NOT NULL,
    password_hash text NOT NULL,
    role text NOT NULL CHECK (role IN ('customer', 'admin', 'florist', 'courier')),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE settings (
    id integer PRIMARY KEY CHECK (id = 1),
    reserve_minutes integer NOT NULL CHECK (reserve_minutes BETWEEN 1 AND 1440),
    preorder_days integer NOT NULL CHECK (preorder_days BETWEEN 1 AND 365),
    assembly_minutes integer NOT NULL CHECK (assembly_minutes BETWEEN 0 AND 1440),
    custom_min_stems integer NOT NULL CHECK (custom_min_stems > 0),
    custom_max_stems integer NOT NULL CHECK (custom_max_stems >= custom_min_stems),
    custom_fee integer NOT NULL CHECK (custom_fee >= 0)
);
INSERT INTO settings VALUES (1, 20, 30, 30, 3, 51, 30000);
CREATE TABLE categories (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE, active boolean NOT NULL DEFAULT true
);
CREATE TABLE skus (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE, name text NOT NULL, kind text NOT NULL CHECK (kind IN ('stem','material','accessory')),
    color text NOT NULL DEFAULT '', unit_price integer NOT NULL CHECK (unit_price >= 0),
    custom_allowed boolean NOT NULL DEFAULT false, active boolean NOT NULL DEFAULT true
);
CREATE TABLE sku_substitutions (
    original_id bigint NOT NULL REFERENCES skus,
    replacement_id bigint NOT NULL REFERENCES skus,
    equivalent boolean NOT NULL,
    PRIMARY KEY (original_id, replacement_id), CHECK (original_id <> replacement_id)
);
CREATE TABLE products (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category_id bigint NOT NULL REFERENCES categories,
    name text NOT NULL, description text NOT NULL, price integer NOT NULL CHECK (price > 0),
    photos text[] NOT NULL, keywords text[] NOT NULL, occasions text[] NOT NULL, colors text[] NOT NULL,
    attributes jsonb NOT NULL,
    active boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE recipes (
    product_id bigint NOT NULL REFERENCES products,
    sku_id bigint NOT NULL REFERENCES skus,
    quantity integer NOT NULL CHECK (quantity > 0),
    allow_substitution boolean NOT NULL,
    PRIMARY KEY (product_id, sku_id)
);
CREATE TABLE batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku_id bigint NOT NULL REFERENCES skus,
    lot text NOT NULL, expires_at timestamptz,
    quantity integer NOT NULL CHECK (quantity >= 0), UNIQUE (sku_id, lot), UNIQUE (id, sku_id)
);
CREATE TABLE zones (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    postal_prefixes text[] NOT NULL CHECK (cardinality(postal_prefixes) > 0),
    tariff integer NOT NULL CHECK (tariff >= 0), active boolean NOT NULL
);
CREATE TABLE slots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    zone_id bigint NOT NULL REFERENCES zones,
    starts_at timestamptz NOT NULL, ends_at timestamptz NOT NULL,
    capacity integer NOT NULL CHECK (capacity > 0), surcharge integer NOT NULL CHECK (surcharge >= 0),
    active boolean NOT NULL, UNIQUE (zone_id, starts_at, ends_at), CHECK (ends_at > starts_at)
);
CREATE TABLE holiday_rules (
    day date PRIMARY KEY, disabled_products bigint[] NOT NULL, substitution_policies text[] NOT NULL,
    capacity_limit integer CHECK (capacity_limit >= 0), cutoff_at timestamptz
);
CREATE TABLE carts (
    id uuid PRIMARY KEY, user_id bigint UNIQUE REFERENCES users,
    guest_token_hash text UNIQUE,
    CHECK (num_nonnulls(user_id, guest_token_hash) = 1),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE cart_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cart_id uuid NOT NULL REFERENCES carts,
    product_id bigint REFERENCES products, custom_recipe jsonb,
    quantity integer NOT NULL CHECK (quantity > 0),
    CHECK (num_nonnulls(product_id, custom_recipe) = 1), UNIQUE (cart_id, product_id)
);
CREATE TABLE orders (
    id uuid PRIMARY KEY,
    cart_id uuid NOT NULL REFERENCES carts,
    idempotency_key text NOT NULL, request_hash text NOT NULL,
    status text NOT NULL CHECK (status IN ('created','awaiting_payment','paid','confirmed','assembling','ready','in_delivery','delivered','cancelled')),
    checkout jsonb NOT NULL,
    slot_id bigint NOT NULL REFERENCES slots,
    delivery jsonb NOT NULL,
    subtotal bigint NOT NULL CHECK (subtotal >= 0), delivery_fee integer NOT NULL CHECK (delivery_fee >= 0),
    reserve_until timestamptz NOT NULL,
    cancellation_requested text, archive boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cart_id, idempotency_key)
);
CREATE INDEX orders_slot_idx ON orders (slot_id, status, reserve_until);
CREATE INDEX orders_expiration_idx ON orders (reserve_until) WHERE status IN ('created','awaiting_payment');
CREATE TABLE order_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id uuid NOT NULL REFERENCES orders,
    product_id bigint REFERENCES products,
    name text NOT NULL, quantity integer NOT NULL CHECK (quantity > 0),
    unit_price bigint NOT NULL CHECK (unit_price >= 0), original_recipe jsonb NOT NULL, actual_recipe jsonb NOT NULL
);
CREATE INDEX order_items_order_idx ON order_items (order_id);
CREATE TABLE reservations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_item_id bigint NOT NULL REFERENCES order_items,
    batch_id bigint NOT NULL,
    original_sku bigint NOT NULL REFERENCES skus, sku_id bigint NOT NULL REFERENCES skus,
    quantity integer NOT NULL CHECK (quantity > 0),
    state text NOT NULL CHECK (state IN ('held','committed','consumed','released')),
    FOREIGN KEY (batch_id, sku_id) REFERENCES batches (id, sku_id)
);
CREATE INDEX reservations_batch_idx ON reservations (batch_id, state);
CREATE INDEX reservations_item_idx ON reservations (order_item_id);
CREATE TABLE substitutions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id bigint NOT NULL REFERENCES order_items,
    original_id bigint NOT NULL REFERENCES skus, replacement_id bigint NOT NULL REFERENCES skus,
    quantity integer NOT NULL CHECK (quantity > 0),
    status text NOT NULL CHECK (status IN ('pending','accepted','rejected')),
    reason text NOT NULL, decided_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX substitutions_pending_idx ON substitutions (item_id, original_id) WHERE status = 'pending';
CREATE TABLE payments (
    order_id uuid PRIMARY KEY REFERENCES orders,
    external_id text NOT NULL UNIQUE, payment_url text NOT NULL,
    amount bigint NOT NULL CHECK (amount >= 0), currency text NOT NULL DEFAULT 'RUB',
    status text NOT NULL CHECK (status IN ('pending','succeeded','failed','expired','refund_required','refunded')),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE deliveries (
    order_id uuid PRIMARY KEY REFERENCES orders,
    external_id text NOT NULL UNIQUE, courier_id bigint REFERENCES users,
    status text NOT NULL CHECK (status IN ('in_delivery','delivered','failed')),
    delivered_at timestamptz, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX deliveries_courier_idx ON deliveries (courier_id);
CREATE TABLE integration_events (
    source text NOT NULL, event_id text NOT NULL, external_id text NOT NULL,
    payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (source, event_id)
);
CREATE TABLE integration_errors (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL, operation text NOT NULL, order_id uuid NOT NULL REFERENCES orders,
    error_type text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE notifications (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id uuid NOT NULL REFERENCES orders,
    event text NOT NULL, recipient text NOT NULL, payload jsonb NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','failed')),
    attempts integer NOT NULL DEFAULT 0, last_error text, next_attempt_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz, UNIQUE (order_id, event)
);
CREATE INDEX notification_queue_idx ON notifications (next_attempt_at) WHERE status IN ('pending','failed');
CREATE TABLE favorites (
    user_id bigint NOT NULL REFERENCES users, product_id bigint NOT NULL REFERENCES products,
    PRIMARY KEY (user_id, product_id)
);
CREATE TABLE reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id uuid NOT NULL UNIQUE REFERENCES orders, user_id bigint NOT NULL REFERENCES users,
    rating integer NOT NULL CHECK (rating BETWEEN 1 AND 5), text text NOT NULL,
    visible boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor text NOT NULL, action text NOT NULL, entity text NOT NULL, entity_id text NOT NULL,
    details jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_entity_idx ON audit_log (entity, entity_id, id);

GRANT SELECT, INSERT, UPDATE ON users, settings, categories, skus, sku_substitutions,
    products, recipes, batches, zones, slots, holiday_rules, carts, cart_items, orders,
    order_items, reservations, substitutions, payments, deliveries, notifications, favorites, reviews TO flower_api;
GRANT SELECT, INSERT ON audit_log, integration_events, integration_errors TO flower_api;
GRANT DELETE ON cart_items, recipes, favorites, sku_substitutions, holiday_rules TO flower_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO flower_api;
