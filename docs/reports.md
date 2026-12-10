# Reports

A report is a text file (`.fex`) with one or more requests. Run it with `dsl run`; add `--sql` to see
the SQL it would send, without running anything.

```
-* Sales of 2024 and later, by year and channel
TABLE FILE SALES
SUM AMOUNT AVE.AMOUNT/D12.2 AS 'Average,Sale'
BY HIGHEST SALE_YEAR
BY CHANNEL
WHERE SALE_DATE GE '2024-01-01'
WHERE CHANNEL EQ 'ONLINE' OR 'PHONE'
END
```

Words may be in upper or lower case, and line breaks do not matter. `-*` starts a comment. `SALES` is
a file of the [catalog](catalog.md); real fields and virtual fields are used alike.

Filtering, calculating, grouping and sorting all happen in the database, in one query. Rows from an
API are first loaded into memory. Only `COMPUTE` is worked out by the engine, on the lines that come
back.

## When something is wrong

The statements of a report run in order, and the report stops at the first one with an error. The
requests before it have been printed; the ones after it are not run, because they may depend on it. The
last message says how far it got, and the exit code is 1:

```text
report.fex:27: error: SIZE is not a field in SALES
dsl: stopped at line 25; 1 of 2 requests completed
```

If the text itself is broken, for instance because an `END` or a `;` is missing, nothing runs: there is
no telling where one request ends and the next begins.

## PRINT and SUM

`PRINT` shows every row. `PRINT *` shows all the real fields. `SUM` adds rows up, with one line for
each combination of `BY` values, or a single line without `BY`.

| After a field | Effect |
| --- | --- |
| `/format` | Show it in another [format](catalog.md#formats): `AMOUNT/D12.2` |
| `AS 'Title'` | Use this heading. A comma starts a new line |
| `NOPRINT` | Leave the column out |

With `SUM`, a prefix chooses another calculation: `AVE.` average, `MIN.`, `MAX.`, `CNT.` number of
values, `CNT.DST.` number of different values. Missing values are left out of all of them. Text and
dates cannot be added up, so they need a prefix or belong in `BY`.

## BY

`BY field` sorts and groups. A value that repeats is printed once. `BY HIGHEST field` sorts from high
to low. `BY HIGHEST 10 field` and `BY LOWEST 10 field` keep only the first ten different values, within
the `BY` fields above it. Missing values count as the lowest. `AS` and `NOPRINT` work here too.

Rows that tie are in the order of the `KEYS` in the access file, so a report always comes out the same.

## WHERE

A row must pass every `WHERE`. The `;` at the end is optional.

| Condition | Meaning |
| --- | --- |
| `EQ` `NE` `GT` `GE` `LT` `LE`, `IS` `IS-NOT` | Comparison |
| `EQ 'A' OR 'B'`, `IN ('A', 'B')`, `NOT IN (...)` | One of several values, or none of them |
| `BETWEEN 1 AND 5`, `NOT BETWEEN 1 AND 5` | Inside a range, both ends included; or outside it |
| `FROM 1 TO 5`, `NOT-FROM 1 TO 5` | The same, in the classic spelling |
| `CONTAINS 'x'`, `OMITS 'x'` | Text that has it, or not |
| `LIKE 'A%'`, `NOT LIKE 'A%'` | `%` stands for any text, `_` for one character |
| `IS MISSING`, `IS-NOT MISSING` | No value, or some value |
| `AND`, `OR`, `NOT`, `( )` | Combine them. `AND` binds tighter than `OR` |

Text is compared exactly, including capitals. Dates are written in quotes, as `'2024-12-31'` or the
way the field shows them: `SALE_MONTH EQ '2024/12'`, `SALE_QUARTER EQ '2024 Q4'`.

`WHERE RECORDLIMIT EQ 100` reads only the first 100 rows that pass the other conditions, before
grouping and sorting. Use it to try a report on a large file.

## DEFINE FILE

Adds virtual fields to a file without touching its master file. They are calculated for each row, and
work like any other field: in `PRINT`, `SUM`, `BY`, `WHERE`, and in the definitions below them.

```
DEFINE FILE SALES
SIZE/A8 = IF AMOUNT LT 100 THEN 'SMALL' ELSE 'LARGE';
COMMISSION/P15.2CM = AMOUNT * 0.02;
PROFIT/P15.2CM = MARGIN - COMMISSION;
END
TABLE FILE SALES
SUM PROFIT AS 'Profit'
BY SIZE AS 'Size'
END
```

Each definition is `NAME/FORMAT = expression;`, and the `;` is required. Without a format, a number gets
`D12.2`; text and dates need one. Write `NAME/FORMAT MISSING ON = ...` for a field that can be missing.

| Statement | Effect on the requests that follow it in the report |
| --- | --- |
| `DEFINE FILE SALES ... END` | These fields, and no others from an earlier `DEFINE FILE SALES` |
| `DEFINE FILE SALES ADD ... END` | These fields as well as the earlier ones |
| `DEFINE FILE SALES CLEAR END` | None. The fields of the master file always stay |
| `DEFINE FILE * CLEAR END` | None, for every file |

A definition may reuse the name of an existing field: after `AMOUNT/P15.2 = AMOUNT * 1.1;`, `AMOUNT` is
the new value. The original is still there as `SALES.AMOUNT`, with its segment in front, and the master
file's own calculations keep using it.

## COMPUTE

Adds columns that are calculated on the finished lines of the report, after `SUM` and `BY`. `DEFINE`
works on each row before that. The difference matters for anything like a percentage: it has to be
taken from the totals, not added up.

```
TABLE FILE SALES
SUM AMOUNT MARGIN
COMPUTE MARGIN_PCT/D6.2% = MARGIN / AMOUNT * 100; AS 'Margin,%'
BY SALE_YEAR
END
```

Each column is `NAME/FORMAT = expression;`, as in `DEFINE FILE`, with `AS` and `NOPRINT` after the `;`.
Several can follow one `COMPUTE`. It may come before or after `BY`, and the columns appear in the order
they are written.

What a name means in a `COMPUTE`:

| Name | With `SUM` | With `PRINT` |
| --- | --- | --- |
| A column from an earlier `COMPUTE` | Its value on this line | The same |
| A field in `BY` | Its value on this line | The same |
| Any other field | Its sum | Its value |
| `AVE.AMOUNT`, `MAX.SALE_DATE`, ... | That aggregate | |

The fields do not have to be in the report. Values are used with all their decimals, even if the report
shows fewer. `WHERE` and `BY` cannot use a `COMPUTE`, because they come first.

### LAST

`LAST name` is the value on the line above, of any column, including the one being calculated:

```
TABLE FILE SALES
SUM AMOUNT
COMPUTE
CHANGE/P15.2CM = AMOUNT - LAST AMOUNT;
RUNNING/P17.2CM = LAST RUNNING + AMOUNT;
YEAR_TO_DATE/P17.2CM = IF SALE_YEAR EQ LAST SALE_YEAR THEN LAST YEAR_TO_DATE + AMOUNT ELSE AMOUNT;
BY SALE_YEAR
BY SALE_MONTH
END
```

The line above is the one printed above, so it depends on `BY`. `LAST` does not start again by itself
when a `BY` value changes; test for it, as `YEAR_TO_DATE` does.

On the first line there is nothing above: numbers count as 0, text as blank, and `LAST AMOUNT IS MISSING`
is true. Without a test for that, `CHANGE` is the whole amount on the first line.

## Expressions

`WHERE`, `COMPUTE`, `DEFINE FILE` and the `DEFINE`s of a master file share the same expressions:

- `+ - * /` on numbers. Dividing by zero gives 0, and `5 / 2` is 2.5.
- `|` joins text. `||` does too, dropping the blanks at the end of the first part.
- `SHIP_DATE - ORDER_DATE` is a number of days. `SHIP_DATE + 7` is a date.
- `IF condition THEN value ELSE value`, where a value may be another `IF`.

The result of a `DEFINE` or `COMPUTE` is fitted to its format. `I` formats drop the fraction, `P` formats round, `A`
formats cut the text, and `YYM`, `YYQ` and `YY` turn a date into its month, quarter or year, ready to
group by.

In a `DEFINE` or `COMPUTE`, missing numbers count as 0 and missing text as blank. With `MISSING ON`, the result is
missing if all the fields it uses are. A calculation with a missing date is always missing.

## Differences from the classic language

- Numbers too wide for their format are shown in full, not as asterisks.
- `AVE.` of a whole-number field has two decimals.
- `LAST` works only in `COMPUTE`, where lines have a fixed order. In a `DEFINE` the result would depend on
  the order in which the database happens to read the rows.
- `SUM` of a text field is an error, where the classic language shows the last value it read.

## Not supported yet

`ACROSS`, `WHERE TOTAL`, `ON TABLE HOLD`, `JOIN`, headings and subtotals,
functions, several verbs in a request, fields from several segments, and Dialog Manager (`-SET`,
`&variables`). The engine says so when it meets one.
