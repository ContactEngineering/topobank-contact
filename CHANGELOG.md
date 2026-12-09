# Changelog for plugin *topobank-contact*

## 1.9.1 (not yet released)

- MAINT: Read measurements with `Topography.read`, as TopoBank 1.75 removes
  `Topography.topography`

## 1.9.0 (2026-08-02)

- ENH: New optional `elastic_modulus` and `elastic_modulus_unit` parameters render
  pressure axes of derived plots in physical units (#26)
- ENH: Contacting points and contact areas are determined from the optimizer's
  active set instead of thresholding forces (#16)
- ENH: Per-step netCDF files report the rigid body displacement and the convergence
  status of each step (#28, #29)
- ENH: Per-step netCDF files are annotated with units (#24)
- ENH: Results include total forces, scan area and rms height, so loads can be shown
  instead of nominal pressures for nonperiodic calculations (#15, #25)
- ENH: Workflow description and reference URL for display in the user interface
- BUG: Raise a clear error for topographies with zero rms height instead of NaN results
- BUG: Validate the `nsteps`/`pressures` workflow parameters
- BUG: Do not call the removed `Topography.get_absolute_url` in the periodicity alert
- DOC: Documented geometry and sign conventions, x/y orientation, the definition of
  E* and load-controlled calculations, with a kinematics figure and example script
  (#22, #27, #30)
- DOC: Documented the composite-roughness recipe for the contact of two rough
  surfaces (#17)
- DOC: Documented the contents of the downloadable results of a contact calculation
- MAINT: Record per-step timing in the contact mechanics workflow
- MAINT: Updated for the split of the REST API from topobank and the removal of the
  plugin architecture (including plugin permissions)
- MAINT: `Folder` -> `Manifest`
- BUILD: Changed build system to hatchling

## 1.8.0 (2025-12-16)

- UPSTREAM: Updated for API changes in topobank 1.66.0

## 1.7.1 (2025-08-19)

- MAINT: Removed unused media root

## 1.7.0 (2025-03-17)

- MAINT: Updated for API changes in topobank v1.57.0
- MAINT: Moved all frontend code to ce-ui

## 1.6.0 (2025-02-11)

- MAINT: Updated for API changes in topobank v1.55.0
- MAINT: Analysis workflows are now referred to by unique names
- BUG: Fixed switching number of steps vs explicit pressures

## 1.5.0 (2024-12-22)

- MAINT: Bumped dependency to ContactMechanics 1.6.0

## 1.4.2 (2024-11-27)

- BUG: API key is `substrate`, not `substrate_str`
- BUG: Return bad request if validation of contact mechanics parameters fails

## 1.4.1 (2024-11-13)

- BUG: Reintroduced data paths
- BUG: Fixed showing of contact mechanics details

## 1.4.0 (2024-11-13)

- MAINT: Updates for API changes in topobank 1.50.0

## 1.3.3 (2024-05-14)

- ENH: Easier input of pressure values and better validation

## 1.3.2 (2024-05-13)

- BUG: Fixed unit conversion in contact mechanics distributions plots

## 1.3.1 (2024-05-13)

- BUG: Fixed pressure input

## 1.3.0 (2024-05-12)

- ENH: Use new `AnalysisCard` component
- MAINT: Updated code to use bootstrap-vue-next components throughout
- MAINT: Update to ContactMechanics 1.2.5

## 1.2.4 (2024-03-22)
 
- BUG: Fixed version discovery

## 1.2.3 (2024-03-21)

- BUILD: Changed build system to flit

## 1.2.2 (2024-03-12)

- MAINT: Compatibility with topobank 1.7.0

## 1.2.1 (2024-01-20)

- MAINT: Update to ContactMechanics 1.2.2
- MAINT: Enforcing PEP-8 style

## 1.2.0 (2023-11-25)

- MAINT: Update to Bootstrap 5

## 1.1.2 (2023-08-21)

- BUG: Fixed resubmitting contact calculations with pressure selection
- BUG: Make sure task modal updates properly when clicking `Run calculation`
- MAINT: More fixes to CSRF injection

## 1.1.1 (2023-08-04)

- BUG: Fixed viewing of contact geometries
- MAINT: Unified CSRF injection

## 1.1.0 (2023-06-11)

- ENH: Unified single page application for analyses, including rewritten
  task status
- ENH: Proper math format of axes labels

## 1.0.2 (2023-04-06)

- BUG: Reverted to old contact mechanics card view

## 1.0.1 (2023-04-06)

- MAINT: Fixes to version discovery

## 1.0.0 (2023-01-31)

- MAINT: Version discovery from VCS

## 0.92.1 (2022-11-11)

- ENH: Made "Tasks" button more prominent in analyses list,
  as for analysis functions using standard plots
- MAINT: Changes because of bokeh 3.0.1, BokehJSONEncoder
  is no more available

## 0.92.0 (2022-10-14)

This is the initial version of the plugin, based on
the code and the functionality of the contact
mechanics calculations in topobank 0.91.1.

Now, as plugin, topobank >= 0.92.0 is needed for usage.
