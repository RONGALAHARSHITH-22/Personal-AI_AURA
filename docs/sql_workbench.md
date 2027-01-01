# Inspecting AURA's SQLite Database with SQL Workbench/J

AURA stores persistent state in SQLite WAL mode with `PRAGMA busy_timeout=5000`, so you can inspect it safely while AURA is running.

## Connection Settings
- **Driver**: `org.sqlite.JDBC` (Xerial `sqlite-jdbc` JAR)
- **JDBC URL**: `jdbc:sqlite:backend/data/aura.db` *(or full path: `jdbc:sqlite:C:/Games/ULTIMATE LONER'S COMPANION/backend/data/aura.db`)*
- **Username / Password**: *(leave blank)*

## Useful Queries
```sql
SELECT id, title, state, autonomy_level, armed, schedule FROM task_queue ORDER BY id DESC;
SELECT task_id, step_index, tool, state FROM task_steps ORDER BY task_id DESC, step_index ASC;
SELECT * FROM emotion_state;
SELECT tool, permission, task_id, autonomy_level, status FROM audit_logs ORDER BY created_at DESC LIMIT 30;
```

Schema reference: see `scripts/dump_schema.sql`.
