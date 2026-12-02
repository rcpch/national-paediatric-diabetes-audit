import asyncio
import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from asgiref.sync import async_to_sync
from dateutil.relativedelta import relativedelta
from django.core.exceptions import ValidationError
from httpx import AsyncClient, HTTPError

from ..general_functions.dgc_centile_calculations import (
    calculate_bmi,
    calculate_centiles_z_scores,
)

logger = logging.getLogger(__name__)


@dataclass
class CentileAndSDS:
    centile: Decimal
    sds: Decimal


@dataclass
class VisitExternalValidationResult:
    height_result: CentileAndSDS | ValidationError | None
    weight_result: CentileAndSDS | ValidationError | None
    bmi: Decimal | None
    bmi_result: CentileAndSDS | ValidationError | None


async def _calculate_centiles_z_scores(
    birth_date: date,
    observation_date: date,
    sex: int,
    measurement_method: str,
    observation_value: Decimal | None,
    async_client: AsyncClient,
) -> CentileAndSDS | None:
    if observation_value is None or observation_value <= 0:
        return None

    try:
        centile, sds = await calculate_centiles_z_scores(
            birth_date=birth_date,
            observation_date=observation_date,
            measurement_method=measurement_method,
            observation_value=observation_value,
            sex=sex,
            async_client=async_client,
        )

        return CentileAndSDS(centile, sds)
    except HTTPError as err:
        logger.warning(
            f"Error calculating centiles and z-scores for {measurement_method} {err}",
            exc_info=True,
        )


# TODO: test questionnaire missing height, weight and observation_date. Do we get blank values for them?


async def validate_visit_async(
    birth_date: date | None,
    observation_date: date | None,
    sex: int | None,
    height: Decimal | None,
    weight: Decimal | None,
    async_client: AsyncClient,
    centiles: Collection[str] = ("height", "weight", "bmi"),
) -> VisitExternalValidationResult:
    """
    centiles selects which of the height, weight and BMI centiles are looked
    up. The BMI itself is always calculated when both measurements are given,
    so centiles=() fills in a BMI without calling the API.
    """
    ret = VisitExternalValidationResult(None, None, None, None)

    if not birth_date:
        logger.warning(
            "Birth date is not specified. Cannot calculate centiles and z-scores."
        )
        return ret

    if not observation_date:
        # We expect visits without height and weight, but those that have them and not an obs date are unexpected
        if height is not None or weight is not None:
            logger.warning(
                "Observation date is not specified. Cannot calculate centiles and z-scores."
            )

        return ret

    # Growth charts stop at 20 years old. The NPDA also stops around there but with the transition to adult care
    # sometimes 20 year olds can appear in the dataset.
    twentieth_bithday = birth_date + relativedelta(years=20)
    if observation_date >= twentieth_bithday:
        observation_date = twentieth_bithday - relativedelta(days=1)

    bmi = None

    valid_height = height is not None
    valid_weight = weight is not None

    if valid_height and height <= 0:
        logger.warning("Height is <=0. Cannot calculate centiles and z-scores.")
        valid_height = False

    if valid_weight and weight <= 0:
        logger.warning("Weight is <=0. Cannot calculate centiles and z-scores.")
        valid_weight = False

    if valid_height and valid_weight:
        bmi = calculate_bmi(height, weight)
        ret.bmi = bmi

    if sex == 1:
        sex = "male"
    elif sex == 2:
        sex = "female"
    else:
        logger.warning(
            "Sex is not known or not specified. Cannot calculate centiles and z-scores."
        )
        return ret

    # A value of None skips the lookup
    validate_height_task = _calculate_centiles_z_scores(
        birth_date,
        observation_date,
        sex,
        "height",
        height if "height" in centiles else None,
        async_client,
    )
    validate_weight_task = _calculate_centiles_z_scores(
        birth_date,
        observation_date,
        sex,
        "weight",
        weight if "weight" in centiles else None,
        async_client,
    )
    validate_bmi_task = _calculate_centiles_z_scores(
        birth_date,
        observation_date,
        sex,
        "bmi",
        bmi if "bmi" in centiles else None,
        async_client,
    )

    # This is the Python equivalent of Promise.allSettled
    # Run all the lookups in parallel but retain exceptions per job rather than returning the first one
    [height_result, weight_result, bmi_result] = await asyncio.gather(
        validate_height_task,
        validate_weight_task,
        validate_bmi_task,
        return_exceptions=True,
    )

    for [result, result_field] in [
        [height_result, "height_result"],
        [weight_result, "weight_result"],
        [bmi_result, "bmi_result"],
    ]:
        if isinstance(result, Exception) and type(result) is not ValidationError:
            raise result

        setattr(ret, result_field, result)

    return ret


def validate_visit_sync(
    birth_date: date,
    observation_date: date | None,
    sex: int | None,
    height: Decimal | None,
    weight: Decimal | None,
) -> VisitExternalValidationResult:
    async def wrapper():
        async with AsyncClient() as client:
            ret = await validate_visit_async(
                birth_date, observation_date, sex, height, weight, client
            )
            return ret

    return async_to_sync(wrapper)()
