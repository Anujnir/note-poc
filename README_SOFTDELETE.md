# Soft Delete for Notes

## Design

The `notes.deleted_at` column stores `NULL` for active notes and a UTC-naive timestamp for trashed notes. Soft deletion sets this timestamp, restore clears it, and permanent deletion removes the row. Shared service helpers enforce ownership and active-state filtering.

## Usage

- `DELETE /notes/{id}` moves a note to trash.
- `GET /notes/trash` lists owned trashed notes newest deletion first.
- `POST /notes/{id}/restore` restores a trashed note.
- `DELETE /notes/{id}/permanent` hard-deletes a trashed note.
- `DELETE /notes/trash` permanently empties only the user's trash.

## Relationship leak points

`User.notes` and `Tag.notes` load rows through SQLAlchemy relationships without an automatic deleted-at filter. They may expose trashed notes outside the note routes. The API avoids those relationships for note reads and reads through `note_service` with explicit `deleted_at` filters. REST exposure of relationship members would need an additional filter or a SQLAlchemy `relationship(..., viewonly=True)`/loader strategy if it is added later.

## Tests

The pytest fixture uses an isolated in-memory SQLite database by default; it does not read or modify the development database. It enables SQLite foreign-key enforcement so cascade behavior is exercised in tests.

```powershell
uv run pytest tests/test_soft_delete_notes.py -v
```
