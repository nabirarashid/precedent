# Re-check sheet: P34 and P35, full run-B command lists (BLIND)

*The main sheet showed only each run's first 40 commands; run B of both these pairs hit that window, and their degeneracy calls depended on it. Below is run B's FULL command list (every command, same 80-char truncation per line). Run A is unchanged — see the pair in docs/notes/pilot-judging-sheet.md. Re-label by hand under rubric v3; nothing here names systems, ranks or outcomes.*

## P34 — Run B, all 50 commands

```
  1. create reproduce.sql
  2. edit 1:1
  3. python reproduce.sql
  4. search_dir "def parse"
  5. open sqlglot/parser.py
  6. open sqlglot/dialects/dialect.py
  7. search_dir "def parse_one" sqlglot
  8. open sqlglot/__init__.py
  9. open sqlglot/dialects/dialect.py
 10. search_file "DATEPART" sqlglot/dialects/dialect.py
 11. search_file "def _to_expression" sqlglot/dialects/dialect.py
 12. search_dir "_to_expression" sqlglot
 13. open sqlglot/dataframe/sql/dataframe.py
 14. search_file "_to_expression" sqlglot/dataframe/sql/dataframe.py
 15. goto 250
 16. search_file "_to_expression" sqlglot/dataframe/sql/dataframe.py
 17. search_file "def _to_expression" sqlglot/dialects/dialect.py
 18. search_dir "_to_expression" sqlglot
 19. open sqlglot/optimizer/qualify_columns.py
 20. search_file "_to_expression" sqlglot/optimizer/qualify_columns.py
 21. search_file "def to_expression" sqlglot/dialects/dialect.py
 22. search_dir "to_expression" sqlglot
 23. open sqlglot/parser.py
 24. search_file "to_expression" sqlglot/parser.py
 25. search_file "to_expression" sqlglot/parser.py
 26. search_file "to_" sqlglot/dialects/dialect.py
 27. goto 579
 28. search_file "def _to_expression" sqlglot/dialects/dialect.py
 29. search_dir "_to_expression" sqlglot
 30. open sqlglot/optimizer/qualify_columns.py
 31. search_file "_to_expression" sqlglot/optimizer/qualify_columns.py
 32. search_file "def _to_expression" sqlglot/dialects/dialect.py
 33. search_dir "_to_expression" sqlglot
 34. search_file "to_" sqlglot/dialects/dialect.py
 35. goto 579
 36. search_file "def to_expression" sqlglot/dialects/dialect.py
 37. search_dir "to_expression" sqlglot
 38. open sqlglot/parser.py
 39. search_file "to_expression" sqlglot/parser.py
 40. search_file "to_" sqlglot/dialects/dialect.py
 41. goto 579
 42. search_file "def to_expression" sqlglot/dialects/dialect.py
 43. search_dir "to_expression" sqlglot
 44. open sqlglot/parser.py
 45. search_file "to_expression" sqlglot/parser.py
 46. search_file "to_" sqlglot/dialects/dialect.py
 47. goto 579
 48. search_file "def to_expression" sqlglot/dialects/dialect.py
 49. search_dir "to_expression" sqlglot
 50. open sqlglot/parser.py
```

Score v3 (0 / 1 / 2): ___   Axes matched: ___

## P35 — Run B, all 42 commands

```
  1. search_file "--run-all" doc
  2. search_dir "--run-all" doc
  3. find_file "dvc-exp-run.rst"
  4. find_file "cli.rst"
  5. find_file "*exp*"
  6. open dvc/command/experiments.py
  7. search_file "--run-all" dvc/command/experiments.py
  8. goto 1207
  9. search_file "if args.run_all:" dvc/command/experiments.py
 10. search_file "args.run_all" dvc/command/experiments.py
 11. goto 521
 12. search_file "repo.experiments.run" dvc/command/experiments.py
 13. search_dir "def run(self" dvc/experiments
 14. search_dir "def run(self" dvc
 15. open dvc/repo/experiments/__init__.py
 16. search_file "def run(self" dvc/repo/experiments/__init__.py
 17. goto 811
 18. open dvc/repo/experiments/run.py
 19. search_file "def reproduce_queued(self" dvc/repo/experiments
 20. search_file "reproduce_queued" dvc/repo/experiments/run.py
 21. search_dir "def reproduce_queued(self" dvc/repo/experiments
 22. open dvc/repo/experiments/__init__.py
 23. scroll_down
 24. scroll_down
 25. goto 600
 26. goto 571
 27. search_dir "def reproduce_queued(self" dvc/repo/experiments
 28. search_file "reproduce_queued" dvc/repo/experiments/__init__.py
 29. goto 374
 30. search_file "_reproduce_revs" dvc/repo/experiments/__init__.py
 31. goto 480
 32. search_file "class ExperimentExistsError" dvc/repo/experiments
 33. search_file "class ExperimentExistsError" dvc/repo/experiments/__init__.py
 34. search_dir "class ExperimentExistsError" dvc/repo/experiments
 35. open dvc/repo/experiments/base.py
 36. edit 374:377
 37. edit 374:377 dvc/repo/experiments/__init__.py
 38. edit 374:377 dvc/repo/experiments/__init__.py
 39. edit 374:377 dvc/repo/experiments/__init__.py
 40. edit 374:377 dvc/repo/experiments/__init__.py
 41. edit 374:377 dvc/repo/experiments/__init__.py
 42. edit 374:377 dvc/repo/experiments/__init__.py
```

Score v3 (0 / 1 / 2): ___   Axes matched: ___

