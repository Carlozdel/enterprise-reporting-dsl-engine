# Catalog files

Each data source has two files with the same name: a **master file** (`sales.mas`) that describes
its fields, and an **access file** (`sales.acx`) that says where the rows are stored. Reports refer
to the source by that name.

## Syntax

```
$ A line starting with $ is a comment. So is one starting with -*
FIELDNAME=SALE_ID, ALIAS=sale_id, USAGE=I9, ACTUAL=I4, TITLE='Sale,ID', $ and so is this
```

- A declaration is a list of `NAME=value` separated by commas and closed with `$`. It may cover
  several lines. The `$` is optional on `FILENAME` and `SEGNAME` declarations.
- Put a value in quotes if it contains a comma or `$`. Write a quote inside it twice: `'Buyer''s'`.
- Names are not case-sensitive, except `ALIAS` and `TABLENAME`, which are passed to the source as
  written.

## Master file (`.mas`)

```
FILENAME=STOCK, SUFFIX=SQLITE, REMARKS='Stock on hand', $
SEGNAME=STOCK, SEGTYPE=S0, $
  FIELDNAME=QTY_ON_HAND,   ALIAS=qty_on_hand,   USAGE=I7C,  ACTUAL=I4, $
  FIELDNAME=LAST_COUNT,    ALIAS=last_count,    USAGE=YYMD, ACTUAL=DATE, MISSING=ON, $
  DEFINE LOW/A1 = IF QTY_ON_HAND LE 10 THEN 'Y' ELSE 'N'; TITLE='Low?', $
```

| Declaration | Attributes |
| --- | --- |
| `FILENAME` (`FILE`) | `SUFFIX`: `DUCKDB`, `POSTGRES`, `SQLITE` or `REST`; `REMARKS` |
| `SEGNAME` (`SEGMENT`) | `SEGTYPE`: `S0` (many rows per parent) or `U` (one); `PARENT`; `DESCRIPTION` |
| `FIELDNAME` (`FIELD`) | `ALIAS`: the column or JSON key; `USAGE` (`FORMAT`); `ACTUAL`; `MISSING=ON` if it can be null; `TITLE`, where a comma starts a new line; `DESCRIPTION` |
| `DEFINE name/format [MISSING ON] = expression;` | `TITLE`, `DESCRIPTION` |

The values of a field may also be given by position: `FIELDNAME=SALE_ID, sale_id, I9, I4, $`.

A `DEFINE` may use fields of the file and any `DEFINE` above it. What can be written in it is described
in [Expressions](reports.md#expressions).

Words of the report language, such as `BY`, `SUM` or `TOTAL`, cannot be names of fields or segments.

### Formats

`ACTUAL` is how the source stores the value. `USAGE` is how reports show it.

| Values | `ACTUAL` | `USAGE` |
| --- | --- | --- |
| Whole numbers | `I1` `I2` `I4` `I8` (bytes) | `I9` (width) |
| Decimals | `P1` to `P20` (bytes) | `P12.2` (total width, decimal places) |
| Floating point | `F4` `D8` | `F7.2` `D12.2` |
| Text | `A30` `A30V` `TX` | `A30` `A30V` `TX50` |
| Dates | `DATE` | `YYMD` `MDYY` `DMYY` `YYM` `YYQ` `YY` and similar |
| Dates with time | `HYYMDS` | `HYYMDS` (`H`, `I`, `S`, `s`, `m`: down to hours ... microseconds) |

A packed decimal of *n* bytes holds 2*n* - 1 digits, so a `DECIMAL(12,2)` column needs `ACTUAL=P7`.

Numeric `USAGE` formats can end in display options: `C` commas, `M` floating `$`, `N` fixed `$`,
`%` percent sign, `B` brackets for negatives, `R` `CR` for negatives, `S` blank for zero, `L` leading
zeros, `E` scientific.

## Access file (`.acx`)

```
SEGNAME=STOCK, TABLENAME=stock, CONNECTION=SQLITE_OPS, KEYS=STORE_ID/PROD_ID, $
```

One declaration for each segment of the master.

| Attribute | Meaning |
| --- | --- |
| `TABLENAME` | The table, optionally with its schema. For `REST`, the resource path |
| `CONNECTION` | A name from `connections.toml` |
| `KEYS` | The key: field names separated by `/`, or how many of the first fields form it |
| `KEYFLD`, `IXFLD` | For a segment with a `PARENT`: the joining fields in the parent, and in this segment |

## Connections (`connections.toml`)

Kept apart from the access files, so pointing the catalog at other servers means changing one file.

| `type` | Settings |
| --- | --- |
| `duckdb`, `sqlite` | `path` |
| `postgres` | `host`, `dbname`, `user`; optional `port`, `passfile`, `sslmode` |
| `rest` | `base_url`; optional `records`, the JSON key that holds the list of rows, and `next`, the key that holds the address of the next page |

Paths are relative to the file. Passwords are not allowed in it: use `passfile`, `~/.pgpass` or the
`PGPASSWORD` variable.
