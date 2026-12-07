cmake_minimum_required(VERSION 3.16)
project(gp100sim LANGUAGES C)

set(GP100_SOURCES "" CACHE PATH "OpenGP100 firmware sources (git/gp100-mods/firmware/opengp100/sources)")
if(NOT EXISTS "${GP100_SOURCES}/cmake/core.cmake")
    message(FATAL_ERROR "Set -DGP100_SOURCES=<repo>/firmware/opengp100/sources")
endif()

# The firmware's own host build of the platform-independent code (gp100_core). Built out of tree; nothing is
# written into the repo.
# The Windows build of the sim is a cross build for CMake, but not for the firmware's CMake (it would try to build the ARM image).
set(CMAKE_CROSSCOMPILING OFF)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
add_subdirectory("${GP100_SOURCES}" "${CMAKE_BINARY_DIR}/fw")

set(FW "${GP100_SOURCES}")
# Firmware files that are NOT hardware (application layer). The hardware layer is replaced by c/*.c.
set(SIM_FW_SOURCES
    ${FW}/app/application.c
    ${FW}/app/feature_flags.c
    ${FW}/app/starter_preset.c
    ${FW}/app/factory_presets.c
    ${FW}/app/user_data_transfer.c
    ${FW}/assets/ui/iq_boot_logo.c
    ${FW}/audio/engine/audio_binding.c
    ${FW}/ui/boot_animation.c
    ${FW}/board/flash_storage.c)

# Effect tracing without linker tricks: in audio_binding.c only, calls of the effect processor go through the sim's
# wrapper (c/sim_trace.c), which calls the real function.
set_source_files_properties(${FW}/audio/engine/audio_binding.c PROPERTIES
    COMPILE_DEFINITIONS "gp100_effect_processor_process=sim_effect_processor_process")

file(GLOB SIM_C_SOURCES CONFIGURE_DEPENDS ${CMAKE_SOURCE_DIR}/c/*.c)
list(REMOVE_ITEM SIM_C_SOURCES ${CMAKE_SOURCE_DIR}/c/sim_cli.c)
add_library(gp100sim_obj OBJECT ${SIM_FW_SOURCES} ${SIM_C_SOURCES})
target_include_directories(gp100sim_obj BEFORE PUBLIC ${CMAKE_SOURCE_DIR}/c/stubs)
target_include_directories(gp100sim_obj PUBLIC ${FW} ${FW}/app ${FW}/board ${FW}/protocol/usb)
target_link_libraries(gp100sim_obj PUBLIC gp100_core)
target_compile_features(gp100sim_obj PUBLIC c_std_11)
set_property(TARGET gp100sim_obj PROPERTY POSITION_INDEPENDENT_CODE ON)

add_library(gp100sim SHARED $<TARGET_OBJECTS:gp100sim_obj>)
find_package(Threads REQUIRED)
target_link_libraries(gp100sim PRIVATE gp100_core m Threads::Threads ${CMAKE_DL_LIBS})

add_executable(gp100sim-cli $<TARGET_OBJECTS:gp100sim_obj> c/sim_cli.c)
target_link_libraries(gp100sim-cli PRIVATE gp100_core m Threads::Threads ${CMAKE_DL_LIBS})
