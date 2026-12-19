CREATE TABLE invoices (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'finalized', 'suspended')),
    unit_price REAL NOT NULL CHECK (unit_price >= 0),
    seats INTEGER NOT NULL CHECK (seats > 0),
    total REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_invoices_account_id ON invoices (account_id);
