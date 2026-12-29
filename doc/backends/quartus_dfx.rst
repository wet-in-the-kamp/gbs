Quartus partial reconfiguration
===============================

The Quartus backend builds designs with reconfigurable partitions from
the same project files as the Vivado one (see :doc:`vivado_dfx`): a
``dfx`` section in the root partition of the platform, ``dfx-platform``
packages, and module groups giving a ``partial-bitstream``. It needs
Quartus Prime Pro Edition.

.. code-block:: yaml

   root:
     - name: top
       deps: [demo.shell]
       sources:
         - {file_type: vhdl, files: [top.vhd]}
       dfx:
         partitions:
           slot:
             instance: shell/slot
             size: {luts: 3000, dsps: 20}
             reference: demo.rm_passthrough
     - name: subtractor
       deps: [demo.rm_subtractor]
       sources:
         - {file_type: dfx-platform, files: [build/platform.zip]}
   output:
     - name: platform
       partition: top
       topcell: top
       target: {part: A5EB013BB23BE4SCS}
       outputs:
         - {type: dfx-platform, path: build/platform.zip}
         - {type: bitstream, path: full.sof}
         - {type: partial-bitstream, path: passthrough.rbf}
     - name: subtractor
       partition: subtractor
       topcell: subtractor
       outputs:
         - {type: partial-bitstream, path: subtractor.rbf}

What differs from Vivado
------------------------

``region``
  Coordinates of the chip planner, ``X<left>_Y<bottom>:X<right>_Y<top>``,
  one or several. The placement region is reserved, and for core logic
  only. The routing region is one unit larger on each side: those of two
  partitions must not overlap, so leave room between them.

``size`` and ``near``
  Resources are ``luts``, ``registers``, ``brams`` (M20K blocks) and
  ``dsps``. ``near`` is a sector of the device, such as ``X1Y0``. See
  `Regions from a size`_.

``instance``
  Below the topcell, with slashes. It may be left out when a plugin
  generating the partition told its entity: gbs then synthesizes the
  design twice, the first time to find the instance.

``constraints``
  SDC files of the reference module. The package holds them and those of
  the static design: a module build reads them all again, except those of
  the reference module it replaces, since a partition database does not
  keep the clocks of the top.

``topcell`` of a module group
  The entity to put in the partition. It may be left out when a plugin
  generating the partition told its entity.

Module sources
  VHDL, Verilog and SDC. Modules hold core logic only.

Quartus version
  A module build needs the version the platform was built with, and stops
  otherwise: the package holds databases of that version only. (Quartus
  can export version-compatible ones, gbs does not.)

Regions from a size
-------------------

With a ``size``, the largest module's use of each resource, gbs finds the
region:

.. code-block:: yaml

   accelerator:
     size: {luts: 3000, dsps: 20, brams: 8}
     near: X1Y0                      # optional
     reference: demo.rm_adder

As for Vivado, it leaves some room above the size for the module to be
placed and routed. An ALM counts as 2 LUTs and 4 registers.

The region is a rectangle, which follows the partial reconfiguration user
guide of Altera (683834):

- It is in one sector if it fits, and otherwise in as few as possible: a
  sector is configured as a whole.
- Its routing region, one unit larger on each side, is one unit inside the
  edges of the sectors.
- Partitions in the same half of a sector are on different rows, since
  they can't share a row clock region, with room for their routing regions
  in between. Those with a ``region`` are avoided too.
- Neither region splits a DSP block, which is two columns wide: the Fitter
  refuses it.

Among these, gbs takes the one with the smallest width plus height.

The build log and the ``manifest.json`` of the package tell the region
and what it has. Any change of the sizes may move it. To keep it, replace
the ``size`` with the ``region`` line of the log.

gbs does not check that the static design fits in the rest of the device:
the Fitter does.

Quartus has no command telling what is where in a device. gbs asks the
Fitter, with a small design that has a region per column and
4 rows, and reads what each has in its placement report. This takes about
2 minutes, once for a build folder: the map is kept in
``dfx/device_map.json`` until the device or the version of Quartus
changes, or ``gbs project clean``. It was tried on Agilex 5 only: when
the report of another device can't be read, gbs asks for a ``region``.

How it works
------------

The platform is a base revision (``PR_BASE``), with the reference modules
in the partitions. Once fitted, its static region and its reference
modules are exported to partition databases, which go in the package. A
module is an implementation revision (``PR_IMPL``) of that static region:
its entity is bound to the partition, and the other partitions keep their
reference modules.

gbs does not compare the ports of a module with those of the partition:
that is left to Quartus.

The device refuses a partial bitstream made for another static region.
gbs sets no user ID in the bitstream: the platform ID register of the
partitions NSL generates reads as its ``simulation_id_c`` generic, 0 by
default.

On an SoC
---------

With ``HPS_INITIALIZATION "HPS FIRST"``, the boot image holds the I/O
of the HPS, the memory controller and the first stage boot loader
(``quartus-hps-periph-rbf``), and Linux loads the fabric
(``quartus-core-rbf``), then the partial bitstreams. The boot image only
changes with the settings of the HPS: other designs load on top of it.

Trusted Firmware-A on Agilex 5
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Partial reconfiguration from Linux needs a change in Trusted Firmware-A
(TF-A), which carries the bitstreams from Linux to the configuration
controller of the device. Without it, the partial bitstream loads and
Linux reports a success, but the first access of the HPS to the fabric
afterwards never completes, and the system hangs.

TF-A isolates the HPS from the fabric before any configuration, and only
connects it again after a full one. It must not isolate it for a partial
one, in ``intel_fpga_config_start()``:

.. code-block:: diff

    #if PLATFORM_MODEL == PLAT_SOCFPGA_AGILEX5
    	/*
    	 * To trigger isolation
    	 * FPGA configuration complete signal should be de-asserted
    	 */
   -	INFO("SOCFPGA: Request SDM to trigger isolation\n");
   -	status = mailbox_send_fpga_config_comp();
   +	if (!CONFIG_TEST_FLAG(flag, PARTIAL_CONFIG)) {
   +		INFO("SOCFPGA: Request SDM to trigger isolation\n");
   +		status = mailbox_send_fpga_config_comp();
    
   -	if (status < 0) {
   -		INFO("SOCFPGA: Isolation for FPGA configuration complete is not executed\n");
   +		if (status < 0) {
   +			INFO("SOCFPGA: Isolation for FPGA configuration complete is not executed\n");
   +		}
    	}
    #endif

The function is in ``socfpga_sip_svc.c``, whose folder depends on the
version:

- ``plat/intel/soc/common/`` in TF-A up to 2.16.0, and in the releases of
  Altera up to ``socfpga_v2.15.1``;
- ``plat/altera/soc/common_intel/`` in the development branch of TF-A.

None of these had the change on 2026-12-28. The Linux kernel needs none.
To tell whether a board is affected, look at its console during a partial
load: the firmware must not print ``Request SDM to trigger isolation``.
This message shows if TF-A is built with ``LOG_LEVEL`` 40 or more, as
debug builds are.
