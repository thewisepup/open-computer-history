ALTER TABLE projects ADD COLUMN description_by_model INTEGER NOT NULL DEFAULT 1;  -- 1 while the description is the model's words, 0 once the user wrote it
