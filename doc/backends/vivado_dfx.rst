Vivado DFX (Partial Reconfiguration)
====================================

With Dynamic Function eXchange (DFX), parts of the FPGA are reconfigured while
the rest keeps running. Two words describe such a design:

- A **reconfigurable partition (RP)** is a slot of the static design: a
  region of the FPGA, and the cell of the design placed there. The static
  design instantiates it, and it does not change.
- A **reconfigurable module (RM)** is one function that can be loaded into
  that slot: an adder, a subtractor... The designer writes RMs. Each one has
  the ports of the RP's cell.

Between the static design and the RMs, something has to isolate the cell
while it is reconfigured, reset it afterwards, and give every RM the same
ports. That boundary can be written by hand (see `Writing the Design`_) or
generated from a description of the interface by a plugin (see `Generated
Boundary`_), which is the easy way.

gbs builds such designs in two steps:

1. A **platform** build, done once: the static design, with a reference RM
   in each RP. It gives a full bitstream to boot from, and
   a platform package (``dfx-platform``) with what module builds need.
2. **Module** builds, done for every new RM: one RM for one RP, from the
   platform package and the sources of the RM only. Each gives a
   partial bitstream to load at run time.

Both may be output groups of one project file, or of different ones: a module
build needs neither the sources nor the constraints of the static design.

What makes a build a platform or a module is declared in its root partition,
with the sources; output groups only list outputs. A flat design becomes a
platform by adding a ``dfx`` section to its root partition, and a module is a
root partition with the platform package among its sources:

.. code-block:: yaml

   root:
     - name: top
       deps:
         - mylib.shell          # instantiates the accel_rp component
       sources:
         - file_type: vhdl
           files: [top.vhd]
       dfx:
         partitions:
           accelerator:
             instance: shell/accel
             size: {luts: 3000, dsps: 20}
             reference: mylib.rm_adder

     - name: subtractor
       deps:
         - mylib.rm_subtractor
       sources:
         - file_type: dfx-platform
           files: [platform/platform.zip]

   output:
     - name: platform
       partition: top
       topcell: top
       target:
         part: xczu2eg-sfvc784-1-i
       outputs:
         - {type: dfx-platform, path: platform/platform.zip}
         - {type: bitstream, path: full_adder.bit}
         - {type: partial-bitstream, path: adder_partial.bit}

     - name: subtractor
       partition: subtractor
       outputs:
         - {type: partial-bitstream, path: subtractor_partial.bit}

This project file shows both builds together. In practice the module builds
usually live in project files of their own, which only need the platform
package, see `Building Modules on Their Own`_.

As in any project, an output of one group that is the source of another is
built first.

Platforms
---------

The ``dfx`` section of the root partition of a platform has ``partitions``,
which maps a name to each reconfigurable partition:

- ``instance`` (optional): path of the reconfigurable cell below the topcell,
  as Vivado writes it (``shell/accel``). Left out, gbs finds the cell after
  synthesis among the black boxes no other partition names: by its entity,
  when a plugin generated it (see below), or else as the only one. It fails,
  listing the black boxes, if none or several match. With an instance and a
  generated cell, gbs checks that the instance is a black box of that entity.
- ``size``: what the largest module uses. gbs finds a region of the device for
  it, see `Size of a Partition`_.
- ``near`` (optional, with ``size``): the clock region to be close to.
- ``region``, instead of ``size``: the region, for those who want to choose it.
  See `Choosing the Region`_.
- ``reference``: the gbs partition (``library.partition``) of the module the
  static design is implemented with, or the name of a root partition of the
  project, whose sources are those of the module. It is the module of the full
  bitstream.
- ``constraints`` (optional): extra XDC files for the synthesis of the
  reference module. Clocks do not belong here: gbs reads the clocks that reach
  the cell from the static design.
- ``file`` (optional): a YAML file describing the partition, see below.

What describes the partition rather than its use in the design may be kept in
a file of its own, to track it in git and share it as a source. This is the
``size`` and ``near``, or the ``region``:

.. code-block:: yaml

   # accelerator.dfx.yaml
   size: {luts: 3000, dsps: 20}

.. code-block:: yaml

   dfx:
     partitions:
       accelerator:
         instance: shell/accel
         file: accelerator.dfx.yaml
         reference: mylib.rm_adder

The path is relative to the project file. A key may be in the file or in the
project, not both. Changing the file rebuilds the platform, as changing the
project file does.

The file may also have an ``interface``, which gbs leaves to plugins. The NSL
plugin generates the logic around the partition from it (decoupler, control
registers, conversion to the flat ports of the black box), see `Generated
Boundary`_. The file is in the platform package, so that module builds have it
too.

Size of a Partition
~~~~~~~~~~~~~~~~~~~

Modules are placed in a region of the device, set aside for them when the
platform is built. The designer only has to tell how large the largest module
will be, in the numbers utilization reports give:

.. code-block:: yaml

   size:
     luts: 3000        # "CLB LUTs" or "Slice LUTs"
     registers: 4000   # "CLB Registers" or "Slice Registers"
     lutrams: 200      # "LUT as Memory": small memories, shift registers
     dsps: 20          # "DSPs"
     brams: 8          # "Block RAM Tile": blocks of 36 kbit, 18 kbit ones are half
     urams: 0          # "URAM"

Only what matters needs to be there. Count what modules use, not what the
region should have: gbs adds the room Vivado needs to place and route them, so
that the LUTs and registers asked for fill at most three quarters of the
region. The region may have more than asked for, DSPs for instance: the build
tells what it has. When ``lutrams`` is left out, the region can hold some, but
not a given number.

This is the size of every module to come, not that of the reference module.
Changing it later means building the platform again, and all its modules. In
doubt, ask for more, as long as the static design has room: the price is a
larger partial bitstream, longer to load.

gbs looks for the region once the static design is synthesized, on the device
as Vivado describes it. The region:

- has whole columns, with every type of site there
- leaves alone the columns shared with I/O banks or the processor, and those
  where the static design has cells at fixed places, or pblocks
- leaves the static design what it uses, with the same margin
- is apart from the other partitions, whether they have a ``size`` or a
  ``region``
- is a rectangle, unless it has to go around columns of something else
  (clocks, configuration, I/O...)
- is the smallest one, on as few clock regions as possible

Its height follows what AMD recommends for the device (UG909):

- on UltraScale and UltraScale+, it stops 5 CLBs before the next clock region
  (15 with URAMs), where Vivado routes the modules. The partial bitstream is
  not smaller for it: whole columns of a clock region are always loaded.
- on 7 series, it has whole clock regions, so that modules are reset once
  loaded. Two regions are not right above each other, unless there is no other
  place as close to their ``near``.

gbs goes no further: it knows neither the timing of the design nor what the
partition is connected to. If timing is not met, try another ``near``, or choose
the region.

``near`` asks for a place, for instance next to the I/O or the processor ports
the partition works with:

.. code-block:: yaml

   size: {luts: 3000, dsps: 20}
   near: X1Y1

This is a clock region, as the Vivado device view and its clock utilization
report name them: X0Y0 is at the bottom left. The region is there if there is
room, otherwise as close as possible.

The build tells the region it found, and the package has it too, in its
manifest. The same design gives the same region, but changing the static
design may move it. To keep it, replace the size with the region the build
tells:

.. code-block:: text

   DFX partition accelerator: region in clock region X1Y1, with 4000 luts,
   2000 lutrams, 8000 registers, 10 brams, 40 dsps. To keep it there, replace
   its size with:
     region:
       - SLICE_X38Y65:SLICE_X47Y114
       - DSP48E2_X3Y26:DSP48E2_X4Y45
       - RAMB36_X5Y13:RAMB36_X5Y22
       - RAMB18_X5Y26:RAMB18_X5Y45

This was tested on a Zynq UltraScale+ board. For 7 series, designs were built,
but not run on a board yet.

The build stops when there is no room, telling what lacks. A module using more
than the size gives a warning; one using more than the region has stops the
build before placement.

Choosing the Region
~~~~~~~~~~~~~~~~~~~

``region`` gives the ranges of sites of the region instead:

.. code-block:: yaml

   region:
     - SLICE_X38Y60:SLICE_X47Y119
     - DSP48E2_X3Y24:DSP48E2_X4Y47

They must hold the largest module, with every type of site it uses: a DSP which
is inside the rectangle, but not listed, is not for modules. On UltraScale and
UltraScale+, stop a few CLBs before the next clock region, as above. On 7
series, full clock region height is recommended. The build does not check the
size of modules then: placement fails if one does not fit.

Outputs
~~~~~~~

- ``dfx-platform``: the platform package, a zip file
- ``bitstream``: the full bitstream, with the reference modules
- ``partial-bitstream``: the partial bitstream of a reference module. With
  several partitions, ``dfx_partition`` tells which.
- the report and checkpoint types of the :doc:`vivado`

A reference module is required: the connections between the static design and
a partition are placed while implementing the static design, then frozen. A
real module there gets them placed for real logic, and gives the bitstream to
boot with.

Modules
-------

The root partition of a module group has the sources of the module and the
platform package, of type ``dfx-platform``. The group needs no ``topcell`` and
no ``target``:

- The part is that of the platform: of the group of the project building the
  package, or else from the manifest of the package. A ``target`` may still be
  given; gbs checks it matches the platform.
- The module is synthesized with the entity of the partition as top, whatever
  the topcell of the group: that entity may be a wrapper a plugin generates
  around the module.
- The partition is the only one of the platform. For a platform with several,
  a ``dfx`` section in the root partition names it:

  .. code-block:: yaml

     root:
       - name: subtractor
         deps: [mylib.rm_subtractor]
         sources:
           - {file_type: dfx-platform, files: [platform/platform.zip]}
         dfx:
           partition: accelerator

XDC files of the root partition are read for the synthesis of the module, out
of context.

Outputs:

- ``partial-bitstream``
- ``bitstream`` (optional): a full bitstream with this module in place of the
  reference module, and other partitions left empty
- the report and checkpoint types of the :doc:`vivado`

Before Vivado gets to it, gbs checks that the module fits the platform, and
stops with a message saying what differs:

- the part of the group and that of the platform
- the partition name
- the ports of the synthesized module and those of the partition

A Vivado version other than that of the platform is only a warning: a newer
Vivado opens the checkpoints of an older one, and an older one fails opening
them. ``pr_verify`` then compares the result with the platform implementation.

Generated Boundary
------------------

With the NSL gbs plugin, the designer describes the interface of the RP in
its file, and writes the RMs; the plugin generates the RP and makes every RM
fit it.

What the designer writes:

1. The ``interface`` of the partition file:

   .. code-block:: yaml

      # accelerator.dfx.yaml
      size: {luts: 3000, dsps: 20}
      interface:
        library: mylib           # library of the generated units and of the RMs
        entity: accel_rp         # the RP, what the static design instantiates
        module: accel_module     # the entity every RM implements
        ports:                   # directions seen from the RM
          in:  {axi4-stream: in, bytes: 3, last: true}
          out: {axi4-stream: out, bytes: 3, last: true}
          irq: out               # std_ulogic; "in 4": std_ulogic_vector

2. The RMs: each one a gbs partition defining entity ``accel_module``, with
   NSL record ports (``in_i : master_t``, ``in_o : slave_t``, ``irq_o``...),
   any generics having defaults.

3. An instance of ``accel_rp`` in the static design, with the same ports plus
   those of its control registers (an AXI4-Lite port, by default).

4. The file declared as a repository, in the platform project and in module
   projects:

   .. code-block:: yaml

      repositories:
        - path: accelerator.dfx.yaml
          loader: nsl-dfx-partition

What the plugin generates and does:

- ``mylib.accel_rp``, the RP: gates on the streams, which close at packet
  boundaries so that no packet is cut, gates on AXI4-MM ports, which close
  between transactions, gates holding plain outputs at rest, a sequencer
  holding the RM in reset while it is reconfigured, and control registers.
  Their driver, NSL's Linux ``nsl,dfx-decoupler`` FPGA bridge, lets the
  kernel reconfigure the RP only once it reports decoupled. Inside is
  the reconfigurable cell, instance ``rm``. The plugin registers its entity
  (``BuildContext.dfx_cell_register()``), so the ``instance`` of the partition
  may be left out.
- ``mylib.accel_rp_rm``, the reconfigurable cell, top of module builds: flat
  ports, which a black box needs, converted to records around the RM. This is
  the cell an RM is placed in, not the RM itself.
- ``mylib.accel_rp_control`` (the control registers, for use outside the RP)
  and ``mylib.accel_rp_pkg`` (stream configurations and components).

An RM that holds work across packets (it took a request and has not
answered it yet) may ask to be stopped cleanly before it is swapped: the
interface option ``shutdown: true`` gives it a shutdown request and
acknowledge. The control registers also hold the platform ID, which tells
whether a partial bitstream fits the running platform (see `Matching
Bitstreams`_). The plugin documentation has the details: keys, ports,
``control`` modes, the policy of each stream gate (hold or drop) and
registers.

Plugins
~~~~~~~

A plugin generating the HDL of a partition from a description registers the
resources with ``BuildContext.generated_sources_register()``. The reference
modules of a platform are resolved apart from the static design, and take the
registered resources in place of the description.

Building Modules on Their Own
-----------------------------

The platform is built once; modules are built many times, often by other
people, in other repositories. A module build only needs:

- the platform package (``platform.zip``), copied or referenced by path
- the sources of the module and of what they depend on
- the part, the partition name and the entity of the partition

A module project then has a single root partition and a single output group:

.. code-block:: yaml

   # modules/subtractor/project.gbs.yaml
   name: subtractor

   repositories:
     - path: ../../lib/repository.gbs.yaml   # module sources, accel_rp_pkg
       loader: yaml

   root:
     name: subtractor
     deps:
       - mylib.rm_subtractor
     sources:
       - file_type: dfx-platform
         files: [../../platform/platform.zip]

   output:
     - name: subtractor
       outputs:
         - {type: partial-bitstream, path: subtractor_partial.bit}

The part and the partition come from the manifest of the package, which must
exist when the project is loaded.

``gbs project build`` there builds the module only: the platform package is a
plain source, never rebuilt from this project. When the platform changes, build
it again in its own project, then the modules, which notice that their package
changed. To split the example of the top of this page, move the ``subtractor``
root partition and output group to such a file, and keep the ``top`` root
partition and the ``platform`` output group where they are.

Writing the Design
------------------

Without a generated boundary, reconfigurable cells have to be black boxes in
the static design:

1. Declare a component for each in a package, and instantiate the component. Do
   not use direct entity instantiation, which needs the entity.
2. Put this package in a gbs partition of its own, which the static design and
   the modules depend on.
3. Make one gbs partition per module. Each one defines an entity named after
   the component, with the same ports.
4. Keep the modules out of the dependencies of the root partition of the
   platform. gbs reports an error otherwise.

Use ``std_logic`` and ``std_logic_vector`` ports, and no generics: modules are
synthesized alone, and their ports must match those of the black box bit for
bit.

Signals leaving a cell are undefined while it is reconfigured, and the module
is in an unknown state afterwards. The static design has to isolate the cell
during that time, then reset it. gbs does not check this.

Build Steps
-----------

Platform:

1. The static design is synthesized with the cells as black boxes. The entity,
   ports and clocks of each cell are read from the result.
2. Each reference module is synthesized out of context, with its own sources
   only.
3. Partitions with a ``size`` get their region. The static design is placed and
   routed with the reference modules, then stripped of them and locked.
4. Bitstreams are written, and the locked static design, the implementation
   with the reference modules and the interface of each partition are
   packaged.

Module:

1. The platform package is checked and unpacked.
2. The module is synthesized out of context.
3. It is placed and routed in the locked static design, the other partitions
   left empty.
4. ``pr_verify`` checks it against the platform implementation.
5. Bitstreams are written.

Each step has its own Vivado process and directory, so steps that do not depend
on each other run in parallel, up to ``max_parallel``. Set it according to the
available memory.

Constraint scripts that plugins generate for the design, such as the clock
domain crossing constraints of NSL, are applied to each module cell as well.

The locked static design is a checkpoint, which works on every device family
with DFX support. Abstract shells, which UltraScale+ and Versal devices allow,
are not used.

Vivado resets the logic of a module once it is loaded, so that its registers
start with their initial values. On 7 series, this needs a region made of whole
clock regions (50 slices high). With another one, the build warns, and modules
must reset their logic themselves.

Matching Bitstreams
-------------------

A partial bitstream only fits the full bitstreams of the same static design.
Loading it over another one can break the running design. Bitstreams that go
together have the same ``USERID``, which is written in the header of ``.bit``
files, and in the manifest of the platform package:

.. code-block:: sh

   strings -n 8 full_adder.bit | head -1
   strings -n 8 subtractor_partial.bit | head -1
   unzip -p platform/platform.zip manifest.json

Limitations
-----------

gbs reports an error for:

- block designs, XCI files and packaged IPs (IPs created by a
  ``vivado-init-tcl`` script are fine in the static design)
- compressed outputs (``bitstream+gzip``)

Vivado running on a remote host is not supported.
