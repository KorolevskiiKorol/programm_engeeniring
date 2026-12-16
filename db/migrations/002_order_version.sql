ALTER TABLE orders ADD COLUMN version bigint NOT NULL DEFAULT 1 CHECK (version > 0);

CREATE FUNCTION increment_order_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.version := OLD.version + 1;
    RETURN NEW;
END;
$$;

CREATE TRIGGER order_version_before_update BEFORE UPDATE ON orders
FOR EACH ROW EXECUTE FUNCTION increment_order_version();
