import json
import logging
import math
import re
import tempfile
from typing import Literal, Union

import numpy as np
import xarray as xr
from muTimer import Timer
from pydantic import field_validator
from ContactMechanics import (FreeFFTElasticHalfSpace,
                              PeriodicFFTElasticHalfSpace)
from ContactMechanics.PlasticSystemSpecialisations import \
    PlasticNonSmoothContactSystem
from ContactMechanics.Systems import NonSmoothContactSystem
from django.conf import settings
from django.core.files import File
from django.core.files.base import ContentFile
from SurfaceTopography import PlasticTopography
from SurfaceTopography.Support.UnitConversion import (
    get_unit_conversion_factor, suggest_length_unit_for_data)
from SurfaceTopography.Uniform.GeometryAnalysis import (
    assign_patch_numbers_area, patch_areas)
from topobank.analysis.registry import register_implementation
from topobank.analysis.workflows import WorkflowImplementation
from topobank.manager.models import Topography
from topobank.manager.utils import render_deepzoom
from topobank_file_processing.json_values import ExtendedJSONEncoder

APP_NAME = "topobank_contact"
VIZ_CONTACT_MECHANICS = "contact-mechanics"

# Open-access reference paper (Röttger et al., Surf. Topogr.: Metrol. Prop. 10
# (2022) 035032).
CE_PAPER_URL = "https://iopscience.iop.org/article/10.1088/2051-672X/ac860a"

CONTACT_MECHANICS_MAX_MB_GRID_PTS_PRODUCT = 100000000
CONTACT_MECHANICS_MAX_MB_GRID_PTS_PER_DIM = 10000

_log = logging.getLogger(__name__)


class IncompatibleTopographyException(RuntimeError):
    pass


def _extract_contacting_points(opt, force_xy):
    """
    Determine the map of contacting points from an optimization result.

    The constrained optimizers report the set of points where the contact
    constraint is active ('active_set'), which is more accurate than
    thresholding the force field. The active set is reported on the
    (possibly padded) computational domain and needs to be cropped to the
    topography region, exactly like the displacement field `opt.x`.

    In a plastic calculation, the active set lacks the points that flow: their
    pressure is held at the hardness, so their contact constraint is not
    active. They carry load and are hence in contact, like all points under
    compressive force. Without an active set, the force is the only criterion.
    """
    carrying_load = np.asarray(force_xy) > 0
    active_set = getattr(opt, "active_set", None)
    if active_set is None:
        return carrying_load
    return carrying_load | np.asarray(
        active_set[: force_xy.shape[0], : force_xy.shape[1]], dtype=bool
    )


def _gap(displacement_xy, heights, offset):
    """
    The gap between the deformed substrate and the surface. It is zero in
    contact and not defined (NaN) where the heights are undefined: there is no
    surface the substrate could have a distance to, or could touch.
    """
    gap_xy = displacement_xy - heights - offset
    defined = np.logical_not(np.ma.getmaskarray(gap_xy))
    gap_xy = np.array(np.ma.filled(gap_xy, np.nan), dtype=float)
    gap_xy[defined & (gap_xy < 0.0)] = 0.0
    return gap_xy


def _next_contact_step(system, history=None, pentol=None, maxiter=None):
    """
    Run a full contact calculation. Try to guess displacement such that areas
    are equally spaced on a log scale.

    Parameters
    ----------
    system : ContactMechanics.Systems.SystemBase
        The contact mechanical system.
    history : tuple
        History returned by past calls to next_step

    Returns
    -------
    displacements : numpy.ndarray
        Current surface displacement field.
    forces : numpy.ndarray
        Current surface pressure field.
    displacement : float
        Current displacement of the rigid surface
    load : float
        Current load.
    area : float
        Current fractional contact area.
    history : tuple
        History of contact calculations.
    """

    # Get topography object from contact system
    topography = system.surface

    try:
        # Reset plastic displacement if this is a plastic calculation. We need to do this because the individual steps
        # are not in order, i.e. the contact is not continuously formed or lifted. Each calculation needs to compute
        # a fresh plastic displacement.
        topography.plastic_displ = np.zeros_like(topography.plastic_displ)
    except AttributeError:
        pass

    # Get substrate object from contact system
    substrate = system.substrate

    # Get the profile as a numpy array
    heights = topography.heights()

    # Find max, min and mean heights
    top = np.max(heights)
    middle = np.mean(heights)
    bot = np.min(heights)

    if history is None:
        step = 0
    else:
        (
            mean_displacements,
            mean_gaps,
            mean_pressures,
            total_contact_areas,
            converged,
        ) = history
        step = len(mean_displacements)

    if step == 0:
        mean_displacements = []
        mean_gaps = []
        mean_pressures = []
        total_contact_areas = []
        converged = np.array([], dtype=bool)

        mean_displacement = -middle
    elif step == 1:
        mean_displacement = -top + 0.01 * (top - middle)
    else:
        # Intermediate sort by area
        sorted_disp, sorted_area = np.transpose(
            sorted(zip(mean_displacements, total_contact_areas), key=lambda x: x[1])
        )

        ref_area = np.log10(np.array(sorted_area + 1 / np.prod(topography.nb_grid_pts)))
        darea = np.append(ref_area[1:] - ref_area[:-1], -ref_area[-1])
        i = np.argmax(darea)
        if i == step - 1:
            mean_displacement = bot + 2 * (sorted_disp[-1] - bot)
        else:
            mean_displacement = (sorted_disp[i] + sorted_disp[i + 1]) / 2

    opt = system.minimize_proxy(
        offset=mean_displacement, pentol=pentol, maxiter=maxiter
    )
    force_xy = opt.jac
    displacement_xy = opt.x[: force_xy.shape[0], : force_xy.shape[1]]
    contacting_points_xy = _extract_contacting_points(opt, force_xy)

    # Use list append for efficiency, convert to arrays only when needed
    if isinstance(mean_displacements, list):
        mean_displacements.append(mean_displacement)
        mean_gaps.append(np.mean(displacement_xy) - middle - mean_displacement)
        mean_load = force_xy.sum() / np.prod(topography.physical_sizes)
        mean_pressures.append(mean_load)
        total_contact_area = contacting_points_xy.sum() / np.prod(
            topography.nb_grid_pts
        )
        total_contact_areas.append(total_contact_area)
        converged = np.append(converged, np.array([opt.success], dtype=bool))
    else:
        mean_displacements = np.append(mean_displacements, [mean_displacement])
        mean_gaps = np.append(
            mean_gaps, [np.mean(displacement_xy) - middle - mean_displacement]
        )
        mean_load = force_xy.sum() / np.prod(topography.physical_sizes)
        mean_pressures = np.append(mean_pressures, [mean_load])
        total_contact_area = contacting_points_xy.sum() / np.prod(
            topography.nb_grid_pts
        )
        total_contact_areas = np.append(total_contact_areas, [total_contact_area])
        converged = np.append(converged, np.array([opt.success], dtype=bool))

    area_per_pt = substrate.area_per_pt
    pressure_xy = force_xy / area_per_pt
    gap_xy = _gap(displacement_xy, topography.heights(), opt.offset)

    return (
        displacement_xy,
        gap_xy,
        pressure_xy,
        contacting_points_xy,
        mean_displacement,
        mean_load,
        total_contact_area,
        (mean_displacements, mean_gaps, mean_pressures, total_contact_areas, converged),
    )


def _contact_at_given_load(
    system, external_force, history=None, pentol=None, maxiter=None
):
    """
    Run a full contact calculation at a given external load.

    Parameters
    ----------
    system : ContactMechanics.Systems.SystemBase
        The contact mechanical system.
    external_force : float
        The force pushing the surfaces together.
    history : tuple
        History returned by past calls to next_step

    Returns
    -------
    displacements : numpy.ndarray
        Current surface displacement field.
    forces : numpy.ndarray
        Current surface pressure field.
    displacement : float
        Current displacement of the rigid surface
    load : float
        Current load.
    area : float
        Current fractional contact area.
    history : tuple
        History of contact calculations.
    """

    # Get topography object from contact system
    topography = system.surface

    try:
        # Reset plastic displacement if this is a plastic calculation. We need to do this because the individual steps
        # are not in order, i.e. the contact is not continuously formed or lifted. Each calculation needs to compute
        # a fresh plastic displacement.
        topography.plastic_displ = np.zeros_like(topography.plastic_displ)
    except AttributeError:
        pass

    # Get substrate object from contact system
    substrate = system.substrate

    # Get the profile as a numpy array
    heights = topography.heights()

    # Find max, min and mean heights
    middle = np.mean(heights)

    if history is None:
        mean_displacements = []
        mean_gaps = []
        mean_pressures = []
        total_contact_areas = []
        converged = np.array([], dtype=bool)
    if history is not None:
        (
            mean_displacements,
            mean_gaps,
            mean_pressures,
            total_contact_areas,
            converged,
        ) = history

    opt = system.minimize_proxy(
        external_force=external_force, pentol=pentol, maxiter=maxiter
    )
    force_xy = opt.jac
    displacement_xy = opt.x[: force_xy.shape[0], : force_xy.shape[1]]
    contacting_points_xy = _extract_contacting_points(opt, force_xy)

    # Use list append for efficiency, convert to arrays only when needed
    if isinstance(mean_displacements, list):
        mean_displacements.append(opt.offset)
        mean_gaps.append(np.mean(displacement_xy) - middle - opt.offset)
        mean_load = force_xy.sum() / np.prod(topography.physical_sizes)
        mean_pressures.append(mean_load)
        total_contact_area = contacting_points_xy.sum() / np.prod(
            topography.nb_grid_pts
        )
        total_contact_areas.append(total_contact_area)
        converged = np.append(converged, np.array([opt.success], dtype=bool))
    else:
        mean_displacements = np.append(mean_displacements, [opt.offset])
        mean_gaps = np.append(mean_gaps, [np.mean(displacement_xy) - middle - opt.offset])
        mean_load = force_xy.sum() / np.prod(topography.physical_sizes)
        mean_pressures = np.append(mean_pressures, [mean_load])
        total_contact_area = contacting_points_xy.sum() / np.prod(
            topography.nb_grid_pts
        )
        total_contact_areas = np.append(total_contact_areas, [total_contact_area])
        converged = np.append(converged, np.array([opt.success], dtype=bool))

    area_per_pt = substrate.area_per_pt
    pressure_xy = force_xy / area_per_pt
    gap_xy = _gap(displacement_xy, topography.heights(), opt.offset)

    return (
        displacement_xy,
        gap_xy,
        pressure_xy,
        contacting_points_xy,
        opt.offset,
        mean_load,
        total_contact_area,
        (mean_displacements, mean_gaps, mean_pressures, total_contact_areas, converged),
    )


#: Directory of the detailed results of one calculation step in storage; the
#: number counts the steps in the order they were computed
_STEP_DIRECTORY = re.compile(r"^step-(\d+)$")

#: Entries of result.json that hold one value per calculation step
_PER_STEP_KEYS = [
    "mean_pressures",
    "mean_forces",
    "total_contact_areas",
    "mean_displacements",
    "mean_gaps",
    "converged",
    "data_paths",
]


def _step_directory(data_path):
    """Name of the directory of a step, without any storage prefix."""
    return str(data_path).rstrip("/").rsplit("/", 1)[-1]


def _download_step_order(metadata):
    """
    Order the calculation steps of a result for download.

    Steps are ordered by increasing mean pressure. Steps without a finite mean
    pressure come last, and steps of equal pressure stay in the order in which
    they were computed.

    Parameters
    ----------
    metadata : dict
        Contents of the result's result.json.

    Returns
    -------
    order : list of int
        Indices into the per-step entries of `metadata`, in download order.
    computation_steps : list of int
        For each entry of `metadata`, the step's position in the order of
        computation.
    """
    data_paths = metadata["data_paths"]
    computation_steps = []
    for i, data_path in enumerate(data_paths):
        match = _STEP_DIRECTORY.match(_step_directory(data_path))
        computation_steps.append(int(match.group(1)) if match else i)

    def key(i):
        try:
            pressure = float(metadata["mean_pressures"][i])
        except (TypeError, ValueError, IndexError, KeyError):
            pressure = math.nan
        finite = math.isfinite(pressure)
        return (not finite, pressure if finite else 0.0, computation_steps[i])

    return sorted(range(len(data_paths)), key=key), computation_steps


class BoundaryElementMethod(WorkflowImplementation):
    class Meta:
        name = "topobank_contact.boundary_element_method"
        display_name = "Contact mechanics"
        visualization_type = VIZ_CONTACT_MECHANICS
        description = (
            "Boundary-element simulation of elastic (or plastic) contact: "
            "presses the surface against a flat counterface and predicts the "
            "real contact area, load and normal displacement as a function of "
            "pressure."
        )
        reference_url = f"{CE_PAPER_URL}#stmpac860as5"

        # Documentation of the output files, included in the README of a
        # downloaded ZIP archive of these results
        download_readme = """\
Contents of a contact mechanics result
======================================

If 'result.json' contains the list 'computation_steps', the calculation steps
are ordered by increasing mean pressure and numbered consecutively in that
order, starting at 0: 'step-0' is the step with the lowest pressure. Steps
whose mean pressure is not a number come last. This is not necessarily the
order in which the steps were computed. Without 'computation_steps' (archives
created by older versions of TopoBank), the steps are numbered in the order in
which they were computed, which need not be the order of their pressures.

'result.json' contains the data of the summary plots, one entry per calculation
step. Entries at the same position of these lists belong to the same step, whose
directory is the entry of 'data_paths' at that position. In particular:

- 'mean_pressures': mean pressure in units of the contact modulus E*. The mean
  pressure is the total force divided by the nominal area of contact A0.
- 'total_contact_areas': fractional contact area A/A0
- 'mean_gaps': mean gap u, in units of the RMS height h_rms
- 'converged': whether the calculation converged within the given limit
- 'data_paths': the directory holding the detailed results of this step
- 'computation_steps' (if present): the position of this step in the order of
  computation, starting at 0

Each of those directories contains:

- 'nc/results.nc', a classic NetCDF file with the maps of this step
- 'json/distributions.json', the pressure, gap and cluster area distributions

The NetCDF file holds the variables

* `contacting_points`: 1 where the surface is in contact, 0 elsewhere
* `pressure`: local pressure (in units of `E*`)
* `gap`: local gap
* `displacement`: local displacement

and the attributes

* `mean_pressure`: mean pressure (in units of `E*`)
* `mean_displacement`: rigid-body displacement of this step (negative values
  indicate deeper penetration)
* `total_contact_area`: total contact area (fractional)
* `converged`: 1 if the optimizer converged, 0 otherwise
* `length_unit`: unit of `gap` and `displacement`
* `elastic_modulus`: physical value of `E*`, if it was given. Multiply
  pressures by this value to obtain physical pressures.
"""

        implementations = {
            Topography: "topography_implementation",
        }

    @classmethod
    def download_layout(cls, result, filenames):
        """
        Present the calculation steps in a downloaded archive in order of
        increasing mean pressure.

        Steps are stored in the order they were computed, which need not be the
        order of their pressures. In the archive the step directories are
        renumbered consecutively in order of pressure, and result.json is
        rewritten to match; the stored files stay as they are.
        """
        metadata = result.result_metadata
        data_paths = metadata.get("data_paths")
        if not data_paths:
            return {}
        order, computation_steps = _download_step_order(metadata)
        renamed = {
            _step_directory(data_paths[i]): f"step-{k}" for k, i in enumerate(order)
        }

        layout = {}
        for filename in filenames:
            directory, separator, rest = filename.partition("/")
            if separator and directory in renamed:
                layout[filename] = (f"{renamed[directory]}/{rest}", None)

        if "result.json" in filenames:
            metadata = dict(metadata)
            for key in _PER_STEP_KEYS:
                values = metadata.get(key)
                if isinstance(values, list) and len(values) == len(data_paths):
                    metadata[key] = [values[i] for i in order]
            metadata["data_paths"] = [f"step-{k}" for k in range(len(order))]
            metadata["computation_steps"] = [computation_steps[i] for i in order]
            layout["result.json"] = (
                "result.json",
                json.dumps(metadata, cls=ExtendedJSONEncoder).encode("utf-8"),
            )

        return layout

    class Parameters(WorkflowImplementation.Parameters):
        # Nonperiodic or periodic boundary conditions; if None, choose from topography's
        # 'is_periodic' flag
        substrate: Union[Literal["nonperiodic", "periodic"], None] = "nonperiodic"
        # Hardness of the substrate in units of E*
        hardness: Union[float, None] = None
        # Number of load steps; if None, "pressures" must be given a list
        nsteps: Union[int, None] = 10
        # Explicit pressure values; if None, choose pressures automatically by using
        # given number of steps (nsteps)
        pressures: Union[list[float], None] = None
        # Maximum number of iterations unless convergence
        maxiter: int = 100
        # Contact modulus E* in physical units of pressure (given by
        # elastic_modulus_unit); if provided, pressure axes of the derived
        # plots (distributions, deep zoom images) are rendered in physical
        # units. The calculation itself is carried out in units of E* and
        # does not depend on this value; the fields stored in the netCDF
        # files remain in units of E*.
        elastic_modulus: Union[float, None] = None
        # Unit of elastic_modulus
        elastic_modulus_unit: str = "GPa"

        @field_validator("nsteps")
        @classmethod
        def _validate_nsteps(cls, value):
            # nsteps may be None (in which case "pressures" must be given), but
            # if it is provided it must be at least 1 - otherwise the load-step
            # loop never runs and downstream code crashes with an opaque
            # TypeError.
            if value is not None and value < 1:
                raise ValueError("'nsteps' must be at least 1.")
            return value

        @field_validator("elastic_modulus")
        @classmethod
        def _validate_elastic_modulus(cls, value):
            if value is not None and value <= 0:
                raise ValueError("'elastic_modulus' must be positive.")
            return value

        @field_validator("pressures")
        @classmethod
        def _validate_pressures(cls, value):
            # pressures may be None (in which case "nsteps" is used), but if it
            # is provided it must be a non-empty list of positive values.
            if value is not None:
                if len(value) < 1:
                    raise ValueError("'pressures' must not be empty.")
                if any(p <= 0 for p in value):
                    raise ValueError("All 'pressures' must be positive.")
            return value

    def topography_implementation(
        self, analysis, progress_recorder=None, timer=None
    ):
        if timer is None:
            timer = Timer()

        substrate_str = self.kwargs.substrate
        hardness = self.kwargs.hardness
        nsteps = self.kwargs.nsteps
        pressures = self.kwargs.pressures
        maxiter = self.kwargs.maxiter
        elastic_modulus = self.kwargs.elastic_modulus
        elastic_modulus_unit = self.kwargs.elastic_modulus_unit

        # Pressures are computed in units of the contact modulus E*. If the
        # user provided a value for E*, the derived plots (distributions,
        # deep zoom images) are rendered in physical units instead.
        if elastic_modulus is None:
            pressure_fac = 1.0
            pressure_unit = "E*"
        else:
            pressure_fac = elastic_modulus
            pressure_unit = elastic_modulus_unit

        topography = analysis.subject
        folder = analysis.folder

        # Check whether function is called with the right substrate_str and issue a warning if not
        alerts = []  # list of dicts with keys 'alert_class', 'message'
        if topography.is_periodic != (substrate_str == "periodic"):
            alert_message = f"Measurement {topography.name} is "
            if topography.is_periodic:
                alert_message += (
                    "periodic, but the analysis is configured for free boundaries."
                )
            else:
                alert_message += "not periodic, but the analysis is configured for periodic boundaries."
            alerts.append(dict(alert_class="alert-warning", message=alert_message))
            _log.warning(
                alert_message + " The user should have been informed in the UI."
            )

        # Get low level topography from SurfaceTopography model
        with timer("read topography"):
            topography = topography.read()

        if topography.dim == 1:
            raise IncompatibleTopographyException(
                "Contact mechanics not implemented for line scans."
            )

        # Limit size of topographies for which this calculation is possible
        nb_grid_pts_x, nb_grid_pts_y = topography.nb_grid_pts
        if nb_grid_pts_x * nb_grid_pts_y > CONTACT_MECHANICS_MAX_MB_GRID_PTS_PRODUCT:
            raise IncompatibleTopographyException(
                f"Topography has ({nb_grid_pts_x}, {nb_grid_pts_y}) points, "
                f"which are more than {CONTACT_MECHANICS_MAX_MB_GRID_PTS_PRODUCT} - "
                "this is currently too large for a Contact mechanics calculation."
            )
        if (
            max(nb_grid_pts_x, nb_grid_pts_y)
            > CONTACT_MECHANICS_MAX_MB_GRID_PTS_PER_DIM
        ):
            raise IncompatibleTopographyException(
                f"Topography has ({nb_grid_pts_x}, {nb_grid_pts_y}) points, "
                f"so more than {CONTACT_MECHANICS_MAX_MB_GRID_PTS_PER_DIM} points "
                "in one direction - this is currently too large for a "
                "Contact mechanics calculation."
            )

        #
        # Choose substrate str from 'is_periodic' flag, if not given
        #
        if substrate_str is None:
            substrate_str = "periodic" if topography.is_periodic else "nonperiodic"

        #
        # Check whether either loads or nsteps is given, but not both
        #
        if (nsteps is None) and (pressures is None):
            raise ValueError(
                "Either 'nsteps' or 'pressures' must be given for contact mechanics calculation."
            )

        if (nsteps is not None) and (pressures is not None):
            raise ValueError(
                "Both 'nsteps' and 'pressures' are given. One must be None."
            )

        kwargs_limits = settings.CONTACT_MECHANICS_KWARGS_LIMITS
        #
        # Check some limits for number of pressures, maxiter, and nsteps
        # (same should be used in HTML page and checked by JS)
        #
        if nsteps and (
            (nsteps < kwargs_limits["nsteps"]["min"])
            or (nsteps > kwargs_limits["nsteps"]["max"])
        ):
            raise ValueError(f"Invalid value for 'nsteps': {nsteps}")
        if pressures and (
            (len(pressures) < 1)
            or (len(pressures) > kwargs_limits["pressures"]["maxlen"])
        ):
            raise ValueError(f"Invalid number of pressures given: {len(pressures)}")
        if (maxiter < kwargs_limits["maxiter"]["min"]) or (
            maxiter > kwargs_limits["maxiter"]["max"]
        ):
            raise ValueError(f"Invalid value for 'maxiter': {maxiter}")

        # Conversion of force units
        force_conv = np.prod(topography.physical_sizes)

        #
        # Some constants
        #
        min_pentol = 1e-12  # lower bound for the penetration tolerance

        if (hardness is not None) and (hardness > 0):
            topography = PlasticTopography(topography, hardness)

        half_space_factory = dict(
            periodic=PeriodicFFTElasticHalfSpace, nonperiodic=FreeFFTElasticHalfSpace
        )

        half_space_kwargs = {}

        substrate = half_space_factory[substrate_str](
            topography.nb_grid_pts, 1.0, topography.physical_sizes, **half_space_kwargs
        )

        if (hardness is not None) and (hardness > 0):
            system = PlasticNonSmoothContactSystem(
                substrate=substrate, surface=topography
            )
        else:
            system = NonSmoothContactSystem(substrate=substrate, surface=topography)

        # Heuristics for the possible tolerance on penetration.
        # This is necessary because numbers can vary greatly
        # depending on the system of units.
        rms_height = topography.rms_height_from_area()
        if rms_height <= 0:
            raise IncompatibleTopographyException(
                "The rms height of this topography is zero; contact mechanics "
                "of a perfectly flat surface is not supported."
            )
        pentol = rms_height / (10 * np.mean(topography.nb_grid_pts))
        pentol = max(pentol, min_pentol)

        netcdf_format = "NETCDF3_64BIT"

        data_paths = []

        if pressures is not None:
            nsteps = len(pressures)

        history = None
        for i in range(nsteps):
            if pressures is None:
                with timer("contact step"):
                    (
                        displacement_xy,
                        gap_xy,
                        pressure_xy,
                        contacting_points_xy,
                        mean_displacement,
                        mean_pressure,
                        total_contact_area,
                        history,
                    ) = _next_contact_step(
                        system, history=history, pentol=pentol, maxiter=maxiter
                    )
            else:
                with timer("contact step"):
                    (
                        displacement_xy,
                        gap_xy,
                        pressure_xy,
                        contacting_points_xy,
                        mean_displacement,
                        mean_pressure,
                        total_contact_area,
                        history,
                    ) = _contact_at_given_load(
                        system,
                        pressures[i] * force_conv,
                        history=history,
                        pentol=pentol,
                        maxiter=maxiter,
                    )

            #
            # Save displacement_xy, gap_xy, pressure_xy and contacting_points_xy to a NetCDF file
            #

            pressure_xy = xr.DataArray(
                pressure_xy, dims=("x", "y")
            )  # maybe define coordinates
            pressure_xy.attrs["units"] = "E*"
            gap_xy = xr.DataArray(gap_xy, dims=("x", "y"))
            gap_xy.attrs["units"] = topography.unit
            displacement_xy = xr.DataArray(displacement_xy, dims=("x", "y"))
            displacement_xy.attrs["units"] = topography.unit
            contacting_points_xy = xr.DataArray(contacting_points_xy, dims=("x", "y"))
            contacting_points_xy.attrs["units"] = "1"  # dimensionless contact mask

            # one dataset per analysis step: smallest unit to retrieve
            dataset = xr.Dataset(
                {
                    "pressure": pressure_xy,
                    "contacting_points": contacting_points_xy,
                    "gap": gap_xy,
                    "displacement": displacement_xy,
                }
            )
            dataset.attrs["mean_pressure"] = mean_pressure  # units of E*
            # Rigid body displacement (offset) of this step, in units of
            # `length_unit`; negative values indicate deeper penetration
            dataset.attrs["mean_displacement"] = mean_displacement
            dataset.attrs["total_contact_area"] = total_contact_area  # fractional
            # Whether the optimizer converged in this step; netCDF has no
            # boolean attributes, hence stored as 0/1
            dataset.attrs["converged"] = int(bool(history[4][-1]))
            dataset.attrs["length_unit"] = topography.unit
            if elastic_modulus is not None:
                # Physical value of the contact modulus E*; multiply
                # pressures (stored in units of E*) by this value to obtain
                # physical pressures
                dataset.attrs["elastic_modulus"] = elastic_modulus
                dataset.attrs["elastic_modulus_unit"] = elastic_modulus_unit
            dataset.attrs["type"] = substrate_str
            if hardness:
                dataset.attrs["hardness"] = (
                    hardness  # TODO how to save hardness=None? Not possible in netCDF
                )

            storage_path = f"step-{i}"
            data_paths.append(storage_path)
            with timer("save results"), tempfile.NamedTemporaryFile(
                prefix="analysis-"
            ) as tmpfile:
                dataset.to_netcdf(tmpfile.name, format=netcdf_format)
                tmpfile.seek(0)
                folder.save_file(f"{storage_path}/nc/results.nc", "der", File(tmpfile))

            #
            # Pressure and gap distribution
            #

            fac = get_unit_conversion_factor(topography.unit, "m")

            hist, edges = np.histogram(
                pressure_xy.data * pressure_fac, density=True, bins=50
            )
            data_dict = {
                "pressure": (edges[1:-1] + edges[2:]) / 2,
                "pressureProbabilityDensity": hist[1:],
                "pressureLabel": "Pressure p",
                "pressureUnit": pressure_unit,
                "pressureProbabilityDensityLabel": "Probability density P(p)",
                "pressureProbabilityDensityUnit": f"{pressure_unit}⁻¹",
            }

            # Of the points with defined heights; the others have no gap
            hist, edges = np.histogram(
                gap_xy.data[np.isfinite(gap_xy.data)], density=True, bins=50
            )
            data_dict.update(
                {
                    "gap": (edges[1:-1] + edges[2:]) / 2,
                    "gapProbabilityDensity": hist[1:],
                    "gapLabel": "Gap g",
                    "gapUnit": topography.unit,
                    "gapSIScaleFactor": fac,
                    "gapProbabilityDensityLabel": "Probability density P(p)",
                    "gapProbabilityDensityUnit": f"{topography.unit}⁻¹",
                    "gapProbabilityDensitySIScaleFactor": 1 / fac,
                }
            )

            #
            # Patch size distribution
            #

            patch_ids = assign_patch_numbers_area(
                np.ascontiguousarray(contacting_points_xy.data), substrate_str == "periodic"
            )[1]
            cluster_areas = patch_areas(patch_ids) * substrate.area_per_pt
            hist, edges = np.histogram(cluster_areas, density=True, bins=50)
            data_dict.update(
                {
                    "clusterArea": (edges[1:-1] + edges[2:]) / 2,
                    "clusterAreaProbabilityDensity": hist[1:],
                    "clusterAreaLabel": "Cluster area A",
                    "clusterAreaUnit": f"{topography.unit}²",
                    "clusterAreaSIScaleFactor": fac * fac,
                    "clusterAreaProbabilityDensityLabel": "Probability density P(A)",
                    "clusterAreaProbabilityDensityUnit": f"{topography.unit}⁻²",
                    "clusterAreaProbabilityDensitySIScaleFactor": 1 / (fac * fac),
                }
            )

            #
            # Write to storage
            #
            folder.save_file(
                f"{storage_path}/json/distributions.json",
                "der",
                ContentFile(
                    json.dumps(data_dict, cls=ExtendedJSONEncoder).encode("utf-8")
                ),
            )

            #
            # Make Deep Zoom Images of pressure, contacting points, gap and displacement
            #

            render_deepzoom(
                pressure_xy.data * pressure_fac,
                folder,
                storage_prefix=f"{storage_path}/dzi/pressure",
                physical_sizes=topography.physical_sizes,
                unit=topography.unit,
                colorbar_title=f"Pressure ({pressure_unit})",
            )
            render_deepzoom(
                contacting_points_xy.data.astype(int),
                folder,
                storage_prefix=f"{storage_path}/dzi/contacting-points",
                physical_sizes=topography.physical_sizes,
                unit=topography.unit,
                cmap="magma",
            )

            unit = suggest_length_unit_for_data("linear", gap_xy.data, topography.unit)
            render_deepzoom(
                gap_xy.data * get_unit_conversion_factor(topography.unit, unit),
                folder,
                storage_prefix=f"{storage_path}/dzi/gap",
                physical_sizes=topography.to_unit(unit).physical_sizes,
                unit=unit,
                colorbar_title=f"Gap ({unit})",
            )

            unit = suggest_length_unit_for_data(
                "linear", displacement_xy.data, topography.unit
            )
            render_deepzoom(
                displacement_xy.data
                * get_unit_conversion_factor(topography.unit, unit),
                folder,
                storage_prefix=f"{storage_path}/dzi/displacement",
                physical_sizes=topography.to_unit(unit).physical_sizes,
                unit=unit,
                colorbar_title=f"Displacement ({unit})",
            )

            progress_recorder.set_progress(i + 1, nsteps)

        mean_displacement, mean_gap, mean_pressure, total_contact_area, converged = (
            history
        )

        mean_pressure = np.array(mean_pressure)
        total_contact_area = np.array(total_contact_area)
        mean_displacement = np.array(mean_displacement)
        mean_gap = np.array(mean_gap)
        converged = np.array(converged)

        data_paths = np.array(data_paths, dtype='str')
        sort_order = np.argsort(mean_pressure)

        return dict(
            name="topobank_contact.boundary_element_method",
            display_name="Contact mechanics",
            unit=topography.unit,
            # Physical value of the contact modulus E* (or None); multiply
            # mean_pressures by this value to obtain physical pressures
            elastic_modulus=elastic_modulus,
            elastic_modulus_unit=elastic_modulus_unit,
            rms_height=rms_height,
            # Total scan area in units of `unit`²; the product of mean
            # pressure and scan area is the total force in units of E*·`unit`²
            scan_area=force_conv,
            area_per_pt=substrate.area_per_pt,
            maxiter=maxiter,
            min_pentol=min_pentol,
            mean_pressures=mean_pressure[sort_order],
            # Total force in units of E*·`unit`²; this is the physically
            # meaningful control quantity for nonperiodic (free boundary)
            # calculations, where the nominal pressure F/A0 has no direct
            # physical interpretation
            mean_forces=mean_pressure[sort_order] * force_conv,
            total_contact_areas=total_contact_area[sort_order],
            mean_displacements=mean_displacement[sort_order] / rms_height,
            mean_gaps=mean_gap[sort_order] / rms_height,
            converged=converged[sort_order],
            data_paths=data_paths[sort_order],
            alerts=alerts,
        )


register_implementation(BoundaryElementMethod)
