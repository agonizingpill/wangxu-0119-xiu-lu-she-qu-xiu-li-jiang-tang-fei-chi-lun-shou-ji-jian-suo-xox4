ALTER TABLE search_hits ADD COLUMN page INTEGER NOT NULL DEFAULT 1;
CREATE TABLE search_candidates (
    search INTEGER NOT NULL REFERENCES searches(id),
    position INTEGER NOT NULL CHECK(position>0),
    entry INTEGER NOT NULL REFERENCES notebook_entries(id),
    score REAL NOT NULL,
    specimen_revision INTEGER NOT NULL,
    PRIMARY KEY(search,position),
    UNIQUE(search,entry)
);
CREATE TABLE search_pages (
    search INTEGER NOT NULL REFERENCES searches(id),
    page INTEGER NOT NULL CHECK(page>0),
    cursor INTEGER NOT NULL CHECK(cursor>=0),
    has_more INTEGER NOT NULL CHECK(has_more IN(0,1)),
    PRIMARY KEY(search,page)
);
