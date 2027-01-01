# python imports
import collections
import logging
import re
from dataclasses import dataclass

import numpy as np

# Third-party imports
import pandas as pd

# RCPCH imports
from project.constants import (
    UNIQUE_IDENTIFIER_ENGLAND,
    UNIQUE_IDENTIFIER_JERSEY,
    get_csv_heading_objects_for_year_and_unique_identifier,
)
from project.npda.general_functions.headings import get_field_heading

# Django imports


# Logging setup
logger = logging.getLogger(__name__)


@dataclass
class ParsedCSVFile:
    df: pd.DataFrame
    identifier_column: str | None
    template_columns: list[str]
    missing_columns: list[str]
    additional_columns: list[str]
    parse_type_error_columns: list[str]
    # Gather all error messages indexed by row number and the field that caused them
    # csv_upload also has one of these and they are merged before saving
    # NB: the nested dict is keyed by model field name, not CSV heading
    # dict[number, dict[str, list[str]]]
    errors_to_return: collections.defaultdict[
        int, collections.defaultdict[str, list[str]]
    ]
    patient_only_rows: frozenset[int]


def csv_read(csv_file, raw_headings=None):
    # Preserve leading zeroes before pandas infers numbers, including for
    # accepted variants of the heading such as "unique reference number ".
    if raw_headings is None:
        raw_headings = read_csv_headings(csv_file)
    identifier_fields = (*UNIQUE_IDENTIFIER_ENGLAND, *UNIQUE_IDENTIFIER_JERSEY)
    names = {entry["heading"] for entry in identifier_fields}
    identifiers = {
        heading: str
        for heading in raw_headings
        if normalise_heading(heading, identifier_fields) in names
    }
    try:
        return pd.read_csv(csv_file, encoding="utf-8", dtype=identifiers)
    except UnicodeDecodeError:
        # This is the default you get from Excel when saving on a UK English machine
        # Other encodings are unlikely. Our dataset doesn't expect non-ASCII characters
        # but we have seen non-breaking spaces sneak in (https://github.com/rcpch/national-paediatric-diabetes-audit/issues/999)
        if hasattr(csv_file, "seek"):
            csv_file.seek(0)
        return pd.read_csv(csv_file, encoding="ISO-8859-1", dtype=identifiers)


def normalise_heading(heading: str, headings_objects: tuple[dict, ...]) -> str:
    """
    Normalise a single CSV heading to its canonical form.

    Strips surrounding whitespace and quotes, renames old template headings
    to their current equivalents, and matches headings case-insensitively.
    Unrecognised headings are returned unchanged.
    """
    # The template published on the RCPCH website has trailing spaces on 'Observation Date: Thyroid Function '
    # issue #1038 - Twinkle users inexplicably submit CSV files with headings that are in quotes.
    heading = heading.strip().strip("'\"")

    # Replace headings which were different from in the old NPDA template with the new
    for obj in headings_objects:
        if "alternative_headings" in obj:
            if heading.lower() in [h.lower() for h in obj["alternative_headings"]]:
                return obj["heading"]

    headings_list = [obj["heading"] for obj in headings_objects]

    # Accept columns case insensitively but replace them with their official version to make life easier later
    if heading not in headings_list and heading.lower() in [
        h.lower() for h in headings_list
    ]:
        return next(c for c in headings_list if c.lower() == heading.lower())

    return heading


def normalise_csv_headings(
    df: pd.DataFrame, headings_objects: tuple[dict, ...]
) -> pd.DataFrame:
    """
    Normalise dataframe column names to their canonical CSV headings.

    Strips surrounding whitespace and quotes, renames old template headings
    to their current equivalents, and matches headings case-insensitively.
    Cell values are left untouched.

    Used both on upload (csv_parse) and when regenerating the data quality
    report from the original stored CSV bytes, which are not normalised on
    save.
    """
    df.columns = [normalise_heading(column, headings_objects) for column in df.columns]
    return df


def repair_float_formatted_identifier(value):
    """
    Repair identifiers serialized as floats by the exporting system
    ('7195730220.0' or '7.19573022E9').

    Excel displays these as clean right-aligned numbers (it parses the
    float and shows it in general format), so a screenshot of the file
    looks valid - but str(value) does not match the digits/whitespace/dash
    check in csv_parse and the whole upload is rejected.

    Values that already pass that check are returned untouched: in
    particular, float('0123456789') would strip a valid leading zero, so
    digit strings must never go through float conversion.
    """
    if isinstance(value, float):
        # pandas inferred a numeric column (every cell parsed as a float)
        if value.is_integer():
            return str(int(value))
        return value

    if isinstance(value, str):
        # Mixed column: float text alongside valid text
        if re.fullmatch(r"[\d\s-]+", value) is not None:
            return value
        try:
            as_float = float(value)
        except ValueError:
            return value
        if as_float.is_integer():
            return str(int(as_float))

    return value


def read_csv_headings(csv_file) -> list[str]:
    """
    Read the first row of the CSV file as data, returning the headings
    verbatim.

    pd.read_csv treats the first row as a header and renames exact duplicate
    headings (NHS Number -> NHS Number.1), which hides duplicates from any
    later check. Reading the row as data instead returns the headings
    exactly as they appear in the file.
    """

    def rewind():
        # Paths are re-opened by pandas on each read, so need no rewinding
        if hasattr(csv_file, "seek"):
            csv_file.seek(0)

    def read(encoding):
        return pd.read_csv(
            csv_file,
            header=None,
            nrows=1,
            dtype=str,
            keep_default_na=False,
            encoding=encoding,
        )

    rewind()
    try:
        header_row = read("utf-8")
    except UnicodeDecodeError:
        # This is the default you get from Excel when saving on a UK English machine
        # Other encodings are unlikely. Our dataset doesn't expect non-ASCII characters
        # but we have seen non-breaking spaces sneak in (https://github.com/rcpch/national-paediatric-diabetes-audit/issues/999)
        rewind()
        header_row = read("ISO-8859-1")

    rewind()

    if header_row.empty:
        return []

    return [str(heading) for heading in header_row.iloc[0]]


def find_duplicate_headings(
    raw_headings: list[str], headings_objects: tuple[dict, ...]
) -> list[tuple[str, int]]:
    """
    Find headings which appear more than once, once normalised to their
    canonical form. Returns (heading, count) pairs sorted by heading.

    Headings which differ only in spacing, quotation marks or capitalisation
    count as duplicates, as do old template headings alongside their current
    equivalents. Empty headings are ignored: they cannot collide with a real
    column and are reported as additional columns instead.
    """
    counts = collections.Counter(
        normalise_heading(heading, headings_objects)
        for heading in raw_headings
        if heading
    )
    return sorted((heading, count) for heading, count in counts.items() if count > 1)


def reject_duplicate_headings(raw_headings, headings_objects: tuple[dict, ...]) -> None:
    """
    Raise ValueError if the CSV's header row contains duplicate headings.

    Duplicate headings make df[column] return a DataFrame instead of a
    Series, which crashes downstream code, so they are rejected up front -
    before pandas has had a chance to rename exact duplicates
    (NHS Number -> NHS Number.1) and hide them.
    """
    duplicate_headings = find_duplicate_headings(raw_headings, headings_objects)

    if duplicate_headings:
        duplicate_summary = ", ".join(
            f"'{heading}' (appears {count} times)"
            for heading, count in duplicate_headings
        )
        raise ValueError(
            f"The CSV file contains duplicate columns: {duplicate_summary}. "
            "Note that columns which differ only in spacing, quotation marks "
            "or capitalisation are also treated as duplicates. Please remove "
            "the duplicate columns and upload the file again."
        )


def csv_parse(csv_file, dataset_year=2021):
    """
    Read the csv file and return a pandas dataframe
    Assigns the correct data types to the columns
    Parses the dates in the columns to the correct format
    """
    # It is possible the csv file has no header row. In this case, we will use the predefined column names
    # The predefined column names are in the HEADINGS_LIST constant and if cast to lowercase, in lowercase_headings_list
    # We will check if the first row of the csv file matches the predefined column names
    # If it does not, we will use the predefined column names
    # If it does, we will use the column names in the csv file
    # The exception is if the first row of the csv file does not match any of the predefined column names, in which case we will reject the csv
    errors_to_return = collections.defaultdict(lambda: collections.defaultdict(list))

    HEADINGS_OBJECTS = get_csv_heading_objects_for_year_and_unique_identifier(
        dataset_year, "all"
    )  # unique_identifier "all" to include both England and Jersey identifiers, as the CSV may contain either and we will detect which one based on the headers present

    # Extract the heading names into a list for easier comparison with the csv file headers.
    HEADINGS_LIST = [obj["heading"] for obj in HEADINGS_OBJECTS]

    # Convert the predefined column names to lowercase
    lowercase_headings_list = [heading.lower() for heading in HEADINGS_LIST]

    raw_headings = read_csv_headings(csv_file)
    df = csv_read(csv_file, raw_headings)

    if any(col.lower() in lowercase_headings_list for col in df.columns):
        # The first row of the csv file matches at least some of the predefined column names
        # We will use the column names in the csv file
        pass
    else:
        # The first row of the csv file does not match the predefined column names
        # We will reject this csv (#391)
        raise ValueError(
            "The first row of the csv file does not match any of the predefined column names. Please include these and upload the file again."
        )

    # Reject duplicate columns up front, before normalisation. The headings
    # are read as data (see read_csv_headings) so that exact duplicates have
    # not been renamed by pandas (NHS Number -> NHS Number.1) and
    # near-duplicates (differing only in spacing, quotes or capitalisation)
    # are caught too.
    reject_duplicate_headings(raw_headings, HEADINGS_OBJECTS)

    # Remove leading and trailing whitespace on column names, strip quotes,
    # rename old template headings and normalise casing (issue #1038)
    df = normalise_csv_headings(df, HEADINGS_OBJECTS)

    if df.empty:
        raise ValueError(
            "The CSV file contains no data rows. Please add patient data and upload again."
        )

    # Pandas has strange behaviour for the first line in a CSV - additional cells become row labels
    # https://github.com/pandas-dev/pandas/issues/47490
    #
    # As a heuristic for this, check the row label for the first row is the number 0
    # If it isn't - you've got too many values in the first row
    if not df.iloc[0].name == 0:
        raise ValueError(
            "Suspected too many values in the first row, please check there are no extra values"
        )

    # Excel exports commonly end with rows of empty cells (",,,,,"), which pandas
    # parses as rows where every value is NaN. They are not data rows: drop the
    # trailing block of them so they are not rejected as rows with a missing
    # unique identifier. Cells containing only whitespace count as empty too.
    # Only trailing rows are dropped so that the row numbers in any errors
    # still match the row's position in the file.
    cell_is_empty = df.isna()
    for column in df.select_dtypes(include="object").columns:
        cell_is_empty[column] = cell_is_empty[column] | df[column].str.strip().eq("")
    empty_row = cell_is_empty.all(axis=1)

    if empty_row.any():
        non_empty_positions = np.flatnonzero(~empty_row)

        if non_empty_positions.size:
            # Keep everything up to and including the last non-empty row
            df = df.iloc[: non_empty_positions[-1] + 1]
        else:
            # Every row is empty - reported as no data rows below
            df = df.iloc[:0]

    if df.empty:
        raise ValueError(
            "The CSV file contains no data rows. Please add patient data and upload again."
        )

    identifier_england = UNIQUE_IDENTIFIER_ENGLAND[0]["heading"]
    identifier_jersey = UNIQUE_IDENTIFIER_JERSEY[0]["heading"]

    # Ensure exactly one identifier column is present
    if not ((identifier_england in df.columns) ^ (identifier_jersey in df.columns)):
        # If both are present
        if identifier_england in df.columns and identifier_jersey in df.columns:
            user_error_message = "Both Unique Reference Number and NHS Number columns are present. Please ensure only one of these is present in the file."
        # Neither present
        else:
            user_error_message = "No unique identifier column is present. Please ensure one of Unique Reference Number or NHS Number is present in the file."
        raise ValueError(user_error_message)

    # Ensure a 2026 dataset is not uploaded with the old template and vice versa - we are using the smoking status field as a canary for this
    # as smoking status changed to include vaping in the 2026 template and so the heading is different between the two templates.
    _2026_smoking_heading = get_field_heading("smoking_vaping_status", 2026)
    _2021_smoking_heading = get_field_heading("smoking_status", 2021)
    if (
        _2026_smoking_heading in df.columns
        and _2021_smoking_heading not in df.columns
        and dataset_year == 2021
    ):
        raise ValueError(
            "This file appears to be using the 2026 template but you have selected 2021 as the dataset year. Please check your file and upload again."
        )
    if (
        _2026_smoking_heading not in df.columns
        and _2021_smoking_heading in df.columns
        and dataset_year == 2026
    ):
        raise ValueError(
            "This file appears to be using the 2021 template but you have selected 2026 as the dataset year. Please check your file and upload again."
        )

    identifier_column = (
        identifier_jersey if identifier_jersey in df.columns else identifier_england
    )

    heading_objects = get_csv_heading_objects_for_year_and_unique_identifier(
        dataset_year=dataset_year,
        unique_identifier="jersey"
        if identifier_column == identifier_jersey
        else "england",
    )

    _headings_list = [obj["heading"] for obj in heading_objects]

    missing_columns = list(set(_headings_list) - set(df.columns))
    additional_columns = list(set(df.columns) - set(_headings_list))

    # Check *all* visit cells before coercion can turn an invalid date into NaT.
    # A partially filled visit must still go through the normal visit validators.
    visit_columns = [h["heading"] for h in heading_objects if h.get("model") == "Visit"]
    patient_only_rows = frozenset()
    if not missing_columns:
        blank_visits = cell_is_empty.loc[df.index, visit_columns].all(axis=1)
        patient_only_rows = frozenset(df.index[blank_visits])

    # Check every row has a unique identifier
    # If not, do not progress and raise error to the user with the row number(s)
    if df[identifier_column].isna().any():
        # Get the row numbers of the rows with no identifier
        na_row_numbers = df[df[identifier_column].isna()].index.tolist()
        if len(na_row_numbers) == 1:
            user_error_message = f"Row {na_row_numbers[0]} has no {identifier_column}. Please ensure all rows have a unique identifier and upload the file again."
        else:
            user_error_message = f"{len(na_row_numbers)} rows have no {identifier_column}. Please ensure all rows have a unique identifier and upload the file again. The rows with no {identifier_column} are: {','.join(map(str, na_row_numbers))}"

        raise ValueError(user_error_message)

    # Repair identifiers that were serialized as floats before the
    # digits/whitespace/dash check, so they are not rejected wholesale
    df[identifier_column] = df[identifier_column].map(repair_float_formatted_identifier)

    # Reject the upload if any identifier value contains characters other than
    # digits, whitespace, or dashes. Spaced/dashed NHS numbers (e.g.
    # "719 573 0220", "719-573 0220") are still accepted because they are
    # normalised downstream; values like "fishfinger" or "abc123" are not.
    invalid_identifier_rows = [
        str(i)
        for i, value in df[identifier_column].items()
        if re.fullmatch(r"[\d\s-]+", str(value)) is None
    ]

    logger.warning(f"Rejected invalid_identifier_rows {invalid_identifier_rows}")
    for row in invalid_identifier_rows:
        logger.warning(f'\t{row}: "{df[identifier_column][int(row)]}"')

    if invalid_identifier_rows:
        if len(invalid_identifier_rows) == 1:
            user_error_message = (
                f"Row {invalid_identifier_rows[0]} has an invalid {identifier_column}. "
                f"It must contain numbers, spaces and dashes only. Please correct it and upload the file again."
            )
        else:
            user_error_message = (
                f"{len(invalid_identifier_rows)} rows have an invalid {identifier_column}. "
                f"It must contain numbers, spaces and dashes only. Please correct them and upload the file again. "
                f"The rows with an invalid {identifier_column} are: {','.join(invalid_identifier_rows)}"
            )
        raise ValueError(user_error_message)

    parse_type_error_columns = []

    for obj in HEADINGS_OBJECTS:
        if obj.get("data_type") != "date":
            continue
        column = obj["heading"]
        if column not in df.columns:
            continue
        column_before = df[column].copy()
        # Support DD/MM/YYYY and DD/MM/YY
        column_after = pd.to_datetime(
            df[column], format="mixed", dayfirst=True, errors="coerce"
        )

        for row_index, (value_before, value_after) in enumerate(
            zip(column_before, column_after, strict=False)
        ):
            # Handle empty strings (including spaces) for optional date columns
            if (
                not pd.isna(value_before)
                and pd.isna(value_after)
                and not (type(value_before) is str and value_before.strip() == "")
            ):
                errors_to_return[row_index][obj["model_field"]].append(
                    "Date format is incorrect (expected DD/MM/YYYY)",
                )

        df[column] = column_after

    # Build dtype map from HEADINGS_OBJECTS — automatically year-correct and
    # identifier-aware. Normalise "int64" → "Int64" so pandas uses its nullable
    # integer type (numpy int64 cannot represent NA, common in optional fields).
    datatypes = {
        obj["heading"]: (
            "Int64"
            if obj.get("data_type") == "int64"
            else obj.get("data_type", "string")
        )
        for obj in HEADINGS_OBJECTS
        if obj.get("data_type") != "date"
    }

    nullable_int_types = {
        "Int8",
        "Int16",
        "Int32",
        "Int64",
        "UInt8",
        "UInt16",
        "UInt32",
        "UInt64",
    }

    # Apply the dtype to non-date columns
    for column, dtype in datatypes.items():
        try:
            if column in df.columns:
                if dtype in nullable_int_types and pd.api.types.is_float_dtype(
                    df[column]
                ):
                    # pandas 2 refuses to cast float64 → nullable int when NaN is present
                    # because numpy's safe-cast rules see NaN as non-representable.
                    # Pre-process the column via a list comprehension:
                    #   - NaN          → None  (becomes pd.NA in the Int64 series)
                    #   - integer-valued float (1.0, 2.0)  → int(v)  (valid; stored as float because of NaN elsewhere in column)
                    #   - non-integer float (99.5)          → kept as-is (bad data)
                    # When bad data is present the subsequent astype() will still raise,
                    # routing the column through parse_type_error_columns as before so
                    # that downstream validation can flag it properly.
                    # Use pd.NA (not None) so pd.Series doesn't infer float64.
                    # pd.Series([1, None]) → float64 in pandas 2.x;
                    # pd.Series([1, pd.NA]) stays object, astype('Int64') works.
                    df[column] = pd.Series(
                        [
                            pd.NA
                            if pd.isna(v)
                            else (int(v) if float(v).is_integer() else v)
                            for v in df[column]
                        ],
                        index=df.index,
                        dtype=object,
                    )
                df[column] = df[column].astype(dtype)
        except (ValueError, TypeError):
            parse_type_error_columns.append(column)
            continue

        # Convert NaN to None-y for nullable fields
        if column in df.columns:
            if dtype == "string":
                df[column] = df[column].fillna(pd.NA)
            elif dtype not in nullable_int_types:
                # nullable int columns already have pd.NA set correctly above;
                # applying where(..., None) on an Int64 series upcasts to object dtype
                df[column] = df[column].where(pd.notnull(df[column]), None)
        # round height and weight if provided to 1 decimal place
        if (
            column
            in [
                "Patient Height (cm)",
                "Patient Weight (kg)",
                "Total Cholesterol Level (mmol/l)",
                "Urinary Albumin Level (ACR)",
            ]
            and column in df.columns
        ):
            if df[column].dtype == np.float64:
                df[column] = df[column].round(1)
            else:
                parse_type_error_columns.append(column)

    # HEADINGS_OBJECTS includes both identifiers ("all"); exclude the unused one.
    unused_identifier = (
        identifier_jersey
        if identifier_column == identifier_england
        else identifier_england
    )
    template_columns = [
        obj["heading"]
        for obj in HEADINGS_OBJECTS
        if obj["heading"] != unused_identifier
    ]

    return ParsedCSVFile(
        df,
        identifier_column,
        template_columns,
        missing_columns,
        additional_columns,
        parse_type_error_columns,
        errors_to_return,
        patient_only_rows,
    )
