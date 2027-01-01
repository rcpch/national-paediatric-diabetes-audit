def gather_unique_patient_and_visit_counts(
    dataframe, is_jersey=False, patient_only_rows=frozenset()
):
    """Count the same rows as the importer, including visits with invalid dates."""
    identifier = "Unique Reference Number" if is_jersey else "NHS Number"
    is_visit = ~dataframe.index.isin(patient_only_rows)
    counts = dataframe.assign(is_visit=is_visit).groupby(identifier)["is_visit"].sum()
    visits_by_patient = {str(key): int(value) for key, value in counts.items()}
    return len(visits_by_patient), visits_by_patient, int(is_visit.sum())
