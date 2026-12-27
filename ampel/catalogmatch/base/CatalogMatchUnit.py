#!/usr/bin/env python
# File:                Ampel-ZTF/ampel/ztf/base/CatalogMatchUnit.py
# License:             BSD-3-Clause
# Author:              Jakob van Santen <jakob.van.santen@desy.de>
# Date:                10.03.2021
# Last Modified Date:  30.11.2022
# Last Modified By:    Simeon Reusch <simeon.reusch@desy.de>

from collections.abc import Callable, Sequence
from functools import cached_property
from typing import (
    Any,
    Literal,
    ParamSpec,
    TypedDict,
    TypeVar,
    overload,
)

import requests
import tenacity
from requests_toolbelt.sessions import (  # type: ignore[import-untyped]
    BaseUrlSession,
)

from ampel.base.LogicalUnit import LogicalUnit
from ampel.core.ContextUnit import ContextUnit


class BaseConeSearchRequest(TypedDict):
    """
    :param use: either extcats or catsHTM, depending on how the catalog is set up.
    :param rs_arcsec: search radius for the cone search, in arcseconds

    In case 'use' is set to 'extcats', 'catq_kwargs' can (or MUST?) contain the names of the ra and dec
    keys in the catalog (see example below), all valid arguments to extcats.CatalogQuert.findclosest
    can be given, such as pre- and post cone-search query filters can be passed.

    In case 'use' is set to 'catsHTM', 'catq_kwargs' SHOULD contain the the names of the ra and dec
    keys in the catalog if those are different from 'ra' and 'dec' the 'keys_to_append' parameters
    is OPTIONAL and specifies which fields from the catalog should be returned in case of positional match:

    if not present: all the fields in the given catalog will be returned.
    if `list`: just take this subset of fields.

    Example (SDSS_spec):
    {
        'use': 'extcats',
        'catq_kwargs': {
            'ra_key': 'ra',
            'dec_key': 'dec'
        },
        'rs_arcsec': 3,
        'keys_to_append': ['z', 'bptclass', 'subclass']
    }

    Example (NED):
    {
        'use': 'catsHTM',
        'rs_arcsec': 20,
        'keys_to_append': ['fuffa1', 'fuffa2', ..],
    }
    """

    name: str
    use: Literal["extcats", "catsHTM"]
    rs_arcsec: float


class ConeSearchRequest(BaseConeSearchRequest, total=False):
    keys_to_append: Sequence[str] | None
    pre_filter: dict[str, Any] | None
    post_filter: dict[str, Any] | None


class CatalogItem(TypedDict):
    body: dict[str, Any]
    dist_arcsec: float


_P = ParamSpec("_P")
_R = TypeVar("_R")


def retry_transient_errors(
    statuses: Sequence[int] = (502, 503, 504, 429, 408),
    max_tries: int = 5,
    factor: float = 2.0,
    max_delay: float = 60.0,
    initial_delay: float = 1.0,
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    # tenacity >=9.2 types retry() as returning a ParamSpec-based
    # _RetryDecorated[P, R] rather than the old WrappedFn-bound Callable.
    # _RetryDecorated satisfies Callable[_P, _R] structurally (it defines a
    # matching __call__), so this annotation stays accurate without
    # depending on tenacity's private _RetryDecorated type.

    transient_statuses = set(statuses)
    return tenacity.retry(
        wait=tenacity.wait_exponential_jitter(
            initial=initial_delay,
            max=max_delay,
            exp_base=factor,
        ),
        stop=tenacity.stop_after_attempt(max_tries),
        retry=tenacity.retry_if_exception_type(requests.ConnectionError)
        | tenacity.retry_if_exception(
            lambda e: (
                isinstance(e, requests.HTTPError)
                and e.response is not None
                and e.response.status_code in transient_statuses
            )
        ),
    )


class CatalogMatchUnitBase:
    """
    A mixin providing catalog matching with catalogmatch-service
    """

    @cached_property
    def session(self) -> BaseUrlSession:
        """
        A session bound to the base URL of the catalogmatch service
        """
        raise NotImplementedError

    @overload
    def _cone_search(
        self,
        method: Literal["any"],
        ra: float,
        dec: float,
        catalogs: Sequence[ConeSearchRequest],
    ) -> list[bool]: ...

    @overload
    def _cone_search(
        self,
        method: Literal["nearest"],
        ra: float,
        dec: float,
        catalogs: Sequence[ConeSearchRequest],
    ) -> list[CatalogItem | None]: ...

    @overload
    def _cone_search(
        self,
        method: Literal["all"],
        ra: float,
        dec: float,
        catalogs: Sequence[ConeSearchRequest],
    ) -> list[list[CatalogItem] | None]: ...

    @retry_transient_errors()
    def _cone_search(
        self,
        method: Literal["any", "nearest", "all"],
        ra: float,
        dec: float,
        catalogs: Sequence[ConeSearchRequest],
    ) -> list[bool] | list[CatalogItem | None] | list[list[CatalogItem] | None]:
        if not -90 <= dec <= 90:
            raise ValueError(
                "Declination angle must be within -90 deg <= angle <= 90 deg, got {dec} deg"
            )
        response = self.session.post(
            f"cone_search/{method}",
            json={
                "ra_deg": ra,
                "dec_deg": dec,
                "catalogs": catalogs,
            },
        )
        response.raise_for_status()
        return response.json()

    def cone_search_any(
        self, ra: float, dec: float, catalogs: Sequence[ConeSearchRequest]
    ) -> list[bool]:
        return self._cone_search("any", ra, dec, catalogs)

    def cone_search_nearest(
        self, ra: float, dec: float, catalogs: Sequence[ConeSearchRequest]
    ) -> list[CatalogItem | None]:
        return self._cone_search("nearest", ra, dec, catalogs)

    def cone_search_all(
        self, ra: float, dec: float, catalogs: Sequence[ConeSearchRequest]
    ) -> list[list[CatalogItem] | None]:
        return self._cone_search("all", ra, dec, catalogs)


class CatalogMatchUnit(CatalogMatchUnitBase, LogicalUnit):
    """
    Catalog matching for LogicalUnits
    """

    require = ("ampel-catalogmatch/url",)

    @cached_property
    def session(self) -> BaseUrlSession:
        assert self.resource is not None
        return BaseUrlSession(base_url=self.resource["ampel-catalogmatch/url"])


class CatalogMatchContextUnit(CatalogMatchUnitBase, ContextUnit):
    """
    Catalog matching for ContextUnits
    """

    @cached_property
    def session(self) -> BaseUrlSession:
        return BaseUrlSession(
            base_url=self.context.config.get(
                "resource.ampel-catalogmatch/url", str, raise_exc=True
            )
        )
