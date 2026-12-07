# ARM build of the real firmware DSP (gp100_core, same flags) plus a tiny harness, linked with the firmware's own
# linker script so ITCM/SDRAM/flash placement is the real one. Run by perf_emu/profile.py in Unicorn.
#   cmake -S sim/perf_emu -B scratch/sim/arm -DCMAKE_TOOLCHAIN_FILE=<sources>/cmake/arm-none-eabi.cmake -DGP100_SOURCES=<sources>
cmake_minimum_required(VERSION 3.16)
project(gp100perf LANGUAGES C)
set(GP100_SOURCES "" CACHE PATH "OpenGP100 firmware sources")
set(CMAKE_CROSSCOMPILING OFF)            # the firmware's CMake would otherwise want the NXP SDK
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -mcpu=cortex-m7 -mthumb -mfpu=fpv5-d16 -mfloat-abi=hard")
set(CMAKE_C_FLAGS_RELWITHDEBINFO "-O2 -g")
set(CMAKE_BUILD_TYPE RelWithDebInfo)
add_subdirectory("${GP100_SOURCES}" "${CMAKE_BINARY_DIR}/fw")
target_compile_options(gp100_core PRIVATE -O3 -ffunction-sections -fdata-sections -fno-common)
add_executable(perf.elf harness.c)
target_include_directories(perf.elf PRIVATE ${GP100_SOURCES})
target_compile_options(perf.elf PRIVATE -ffunction-sections -fdata-sections -fno-common)
target_link_libraries(perf.elf PRIVATE gp100_core)
set(GP100_LD "${GP100_SOURCES}/linker/gp100_flexspi.ld" CACHE FILEPATH "linker script (placement experiments: point this at an edited copy)")
target_link_options(perf.elf PRIVATE -mcpu=cortex-m7 -mthumb -mfpu=fpv5-d16 -mfloat-abi=hard -nostartfiles
    --specs=nano.specs --specs=nosys.specs -T${GP100_LD} -Wl,--defsym=__stock_slot_build=1 -Wl,--gc-sections
    -Wl,--build-id=none -Wl,-Map=${CMAKE_BINARY_DIR}/perf.map)
set_target_properties(perf.elf PROPERTIES LINK_DEPENDS "${GP100_LD}")
