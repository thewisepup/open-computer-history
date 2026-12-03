ALTER TABLE projects ADD COLUMN description_by_model INTEGER NOT NULL DEFAULT 0;  -- 1 while the description is the model's words

UPDATE projects SET description_by_model = 1 WHERE description IS NOT NULL;
