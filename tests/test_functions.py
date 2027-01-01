import numpy as np
import pydantic
import pytest
from SurfaceTopography import NonuniformLineScan as STNonuniformLineScan
from SurfaceTopography import Topography as STTopography
from topobank.testing.factories import ManifestSetFactory
from topobank.testing.utils import (AnalysisResultMock, DummyProgressRecorder,
                                    FakeTopographyModel)

from topobank_contact.workflows import (BoundaryElementMethod,
                                        IncompatibleTopographyException)


def test_contact_mechanics_incompatible_topography():
    x = np.arange(10)
    arr = 2 * x
    t = STNonuniformLineScan(x, arr, unit="nm").detrend("center")
    topography = FakeTopographyModel(t)

    with pytest.raises(IncompatibleTopographyException):
        BoundaryElementMethod().topography_implementation(
            AnalysisResultMock(topography, folder=ManifestSetFactory())
        )


def test_contact_mechanics_of_a_measurement_without_unit_says_so():
    """Files of x,y,z points carry no unit and the user may not have set one.
    That used to fail when writing the result ('length_unit' of None)."""
    x, y = np.mgrid[:16, :16] / 16
    heights = 0.05 * np.cos(6 * np.pi * x) * np.cos(4 * np.pi * y)
    topography = FakeTopographyModel(STTopography(heights, physical_sizes=(1.0, 1.0)))
    assert topography.read().unit is None

    with pytest.raises(IncompatibleTopographyException, match="no length unit"):
        BoundaryElementMethod().topography_implementation(
            AnalysisResultMock(topography, folder=ManifestSetFactory())
        )


def test_contact_mechanics_whether_given_pressures_in_result(
    simple_linear_2d_topography,
):
    given_pressures = [2e-3, 1e-2]
    topography = FakeTopographyModel(simple_linear_2d_topography)
    result = BoundaryElementMethod(
        nsteps=None, pressures=given_pressures
    ).topography_implementation(
        AnalysisResultMock(topography, folder=ManifestSetFactory()),
        progress_recorder=DummyProgressRecorder(),
    )

    np.testing.assert_almost_equal(result["mean_pressures"], given_pressures)


def test_contact_mechanics_flat_topography_raises():
    t = STTopography(np.zeros((16, 16)), physical_sizes=(1.0, 1.0), unit="nm")
    topography = FakeTopographyModel(t)

    with pytest.raises(IncompatibleTopographyException):
        BoundaryElementMethod().topography_implementation(
            AnalysisResultMock(topography, folder=ManifestSetFactory()),
            progress_recorder=DummyProgressRecorder(),
        )


def test_contact_mechanics_step_file_annotations(simple_linear_2d_topography):
    topography = FakeTopographyModel(simple_linear_2d_topography)
    folder = ManifestSetFactory()
    result = BoundaryElementMethod(
        nsteps=None, pressures=[1e-2]
    ).topography_implementation(
        AnalysisResultMock(topography, folder=folder),
        progress_recorder=DummyProgressRecorder(),
    )

    dataset = folder.read_xarray("step-0/nc/results.nc")

    # Units are annotated on all variables and on the dataset (issue #24)
    unit = simple_linear_2d_topography.unit
    assert dataset.pressure.attrs["units"] == "E*"
    assert dataset.gap.attrs["units"] == unit
    assert dataset.displacement.attrs["units"] == unit
    assert dataset.contacting_points.attrs["units"] == "1"
    assert dataset.attrs["length_unit"] == unit

    # The rigid body displacement (offset) and the convergence status are
    # reported for each step (issues #28, #29). The result dict stores
    # displacements normalized by the rms height.
    assert dataset.attrs["mean_displacement"] == pytest.approx(
        result["mean_displacements"][0] * result["rms_height"]
    )
    assert dataset.attrs["converged"] in (0, 1)
    assert dataset.attrs["mean_pressure"] == pytest.approx(
        result["mean_pressures"][0]
    )

    # The reported contact area is consistent with the contacting points map
    # from the optimizer's active set (issue #16)
    nb_pts = np.prod(dataset.contacting_points.shape)
    assert dataset.attrs["total_contact_area"] == pytest.approx(
        dataset.contacting_points.data.sum() / nb_pts
    )


@pytest.mark.parametrize("substrate", ["nonperiodic", "periodic"])
def test_plastic_points_are_in_contact(substrate):
    # Pressures cannot exceed the hardness, so the contact area must be at
    # least the mean pressure divided by the hardness, also in steps that did
    # not converge
    hardness = 0.02
    pressures = [1e-3, 5e-3, 1e-2]
    x, y = np.mgrid[:32, :32] / 32
    heights = 0.05 * np.cos(6 * np.pi * x) * np.cos(4 * np.pi * y)
    topography = FakeTopographyModel(
        STTopography(heights, physical_sizes=(1.0, 1.0), unit="nm")
    )
    folder = ManifestSetFactory()
    result = BoundaryElementMethod(
        substrate=substrate,
        hardness=hardness,
        nsteps=None,
        pressures=pressures,
    ).topography_implementation(
        AnalysisResultMock(topography, folder=folder),
        progress_recorder=DummyProgressRecorder(),
    )

    areas = np.array(result["total_contact_areas"])
    mean_pressures = np.array(result["mean_pressures"])
    assert (areas >= mean_pressures / hardness * (1 - 1e-6)).all()

    for i, area in enumerate(areas):
        dataset = folder.read_xarray(f"step-{i}/nc/results.nc")
        in_contact = dataset.contacting_points.data.astype(bool)
        # Some points flow, and all points that carry load are in contact
        assert np.isclose(dataset.pressure.data, hardness).any()
        assert in_contact[dataset.pressure.data > 0].all()
        assert area == pytest.approx(in_contact.mean())


def test_contact_mechanics_physical_units(simple_linear_2d_topography):
    topography = FakeTopographyModel(simple_linear_2d_topography)
    folder = ManifestSetFactory()
    result = BoundaryElementMethod(
        nsteps=None,
        pressures=[1e-2],
        elastic_modulus=250.0,
        elastic_modulus_unit="GPa",
    ).topography_implementation(
        AnalysisResultMock(topography, folder=folder),
        progress_recorder=DummyProgressRecorder(),
    )

    # The physical value of E* is passed through to the analysis result
    # and the netCDF attributes (issue #26)
    assert result["elastic_modulus"] == pytest.approx(250.0)
    assert result["elastic_modulus_unit"] == "GPa"

    dataset = folder.read_xarray("step-0/nc/results.nc")
    assert dataset.attrs["elastic_modulus"] == pytest.approx(250.0)
    assert dataset.attrs["elastic_modulus_unit"] == "GPa"
    # The stored fields remain in units of E*
    assert dataset.pressure.attrs["units"] == "E*"
    assert dataset.attrs["mean_pressure"] == pytest.approx(1e-2)

    # The pressure distribution is rendered in physical units
    distributions = folder.read_json("step-0/json/distributions.json")
    assert distributions["pressureUnit"] == "GPa"
    assert distributions["pressureProbabilityDensityUnit"] == "GPa⁻¹"
    # Pressures extend up to the order of the physical mean pressure,
    # i.e. values are scaled by E*
    assert max(distributions["pressure"]) > 1e-2 * 250.0


def test_contact_mechanics_rejects_nonpositive_elastic_modulus():
    with pytest.raises(pydantic.ValidationError):
        BoundaryElementMethod(elastic_modulus=-1.0)


def test_contact_mechanics_reports_forces_and_scan_area(
    simple_linear_2d_topography,
):
    topography = FakeTopographyModel(simple_linear_2d_topography)
    given_pressures = [2e-3, 1e-2]
    result = BoundaryElementMethod(
        nsteps=None, pressures=given_pressures
    ).topography_implementation(
        AnalysisResultMock(topography, folder=ManifestSetFactory()),
        progress_recorder=DummyProgressRecorder(),
    )

    scan_area = np.prod(simple_linear_2d_topography.physical_sizes)
    assert result["scan_area"] == pytest.approx(scan_area)
    assert result["unit"] == simple_linear_2d_topography.unit
    assert result["rms_height"] == pytest.approx(
        simple_linear_2d_topography.rms_height_from_area()
    )
    # Total force is nominal pressure times scan area (issues #15, #25)
    np.testing.assert_allclose(
        result["mean_forces"], np.array(given_pressures) * scan_area
    )


@pytest.mark.parametrize(["x_dim", "y_dim"], [[20000, 10000], [9999999, 3]])
def test_exception_topography_too_large_for_contact_mechanics(
    x_dim, y_dim, mocker, simple_linear_2d_topography
):
    topo = FakeTopographyModel(simple_linear_2d_topography)

    # patch raw topography in order to return a higher number of grid points
    m = mocker.patch(
        "SurfaceTopography.Topography.nb_grid_pts", new_callable=mocker.PropertyMock
    )
    m.return_value = (
        x_dim,
        y_dim,
    )  # this make the topography returning high numbers of grid points

    with pytest.raises(IncompatibleTopographyException):
        BoundaryElementMethod().topography_implementation(
            AnalysisResultMock(topo, folder=ManifestSetFactory())
        )


@pytest.mark.parametrize(
    ["topo_is_periodic", "substrate", "exp_num_alerts"],
    [
        [False, "nonperiodic", 0],
        [False, "periodic", 1],
        [True, "nonperiodic", 1],
        [True, "periodic", 0],
    ],
)
def test_alert_if_topographys_periodicity_does_not_match(
    simple_linear_2d_topography, topo_is_periodic, substrate, exp_num_alerts
):
    topo = FakeTopographyModel(
        simple_linear_2d_topography, is_periodic=topo_is_periodic
    )
    result = BoundaryElementMethod(
        substrate=substrate,
    ).topography_implementation(
        AnalysisResultMock(topo, folder=ManifestSetFactory()),
        progress_recorder=DummyProgressRecorder(),
    )

    assert len(result["alerts"]) == exp_num_alerts


@pytest.mark.django_db
@pytest.mark.parametrize("substrate", ["nonperiodic", "periodic"])
@pytest.mark.parametrize(
    "kwargs",
    [
        dict(nsteps=4, pressures=None),
        dict(nsteps=None, pressures=[1e-3, 1e-2]),
        dict(nsteps=None, pressures=[1e-3, 1e-2], hardness=0.02),
    ],
)
def test_undefined_points_are_never_in_contact(substrate, kwargs):
    """A map with undefined points is computed: there is no surface at these
    points, so they carry no load, are not in contact and have no gap."""
    x, y = np.mgrid[:32, :32] / 32
    heights = np.ma.masked_array(0.05 * np.cos(6 * np.pi * x) * np.cos(4 * np.pi * y))
    heights[10:14, 10:14] = np.ma.masked
    # The highest point of the map, which would touch first
    heights[0, 0] = np.ma.masked
    undefined = np.ma.getmaskarray(heights)
    topography = FakeTopographyModel(
        STTopography(heights, physical_sizes=(1.0, 1.0), unit="nm")
    )
    folder = ManifestSetFactory()
    result = BoundaryElementMethod(substrate=substrate, **kwargs).topography_implementation(
        AnalysisResultMock(topography, folder=folder),
        progress_recorder=DummyProgressRecorder(),
    )

    areas = result["total_contact_areas"]
    assert len(areas) == (kwargs["nsteps"] or len(kwargs["pressures"]))
    assert np.isfinite(result["mean_pressures"]).all()
    assert np.isfinite(result["mean_gaps"]).all()
    for i, area in enumerate(areas):
        dataset = folder.read_xarray(f"step-{i}/nc/results.nc")
        in_contact = dataset.contacting_points.data.astype(bool)
        assert not in_contact[undefined].any()
        assert (dataset.pressure.data[undefined] == 0).all()
        # No gap where there is no surface; a gap everywhere else
        assert np.isnan(dataset.gap.data[undefined]).all()
        assert np.isfinite(dataset.gap.data[~undefined]).all()
        assert (dataset.gap.data[~undefined] >= 0).all()
        assert np.isfinite(dataset.displacement.data).all()
        # The contact area is a fraction of all points of the map (the steps
        # are stored in the order they were computed in, the results are
        # listed by pressure)
        assert any(a == pytest.approx(in_contact.mean()) for a in areas)
        assert area > 0
        distributions = folder.read_json(f"step-{i}/json/distributions.json")
        assert np.isfinite(distributions["gap"]).all()
        assert np.isfinite(distributions["gapProbabilityDensity"]).all()
