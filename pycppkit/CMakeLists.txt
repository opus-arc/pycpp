cmake_minimum_required(VERSION 3.24)
set(CMAKE_OSX_DEPLOYMENT_TARGET "13.0" CACHE STRING "Minimum macOS for shared extensions")
project(pycpp LANGUAGES CXX)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
get_filename_component(pkg "${CMAKE_CURRENT_SOURCE_DIR}/.." ABSOLUTE)
# Ninja checks this list before building, even on a direct ninja invocation.
file(GLOB_RECURSE sources RELATIVE "${pkg}" CONFIGURE_DEPENDS
    "${pkg}/*.cpp" "${pkg}/*.cc" "${pkg}/*.cxx")
get_filename_component(private_dir "${CMAKE_CURRENT_SOURCE_DIR}" NAME)
list(FILTER sources EXCLUDE REGEX "^${private_dir}/|(^|/)[.]|(^|/)__pycache__/")
if(private_dir STREQUAL "_pycpp")
    # Removing the bridge detaches the entire target, including units that include it.
    file(GLOB bridge CONFIGURE_DEPENDS "${pkg}/pycpp-bridge.hpp")
    if(NOT bridge)
        set(sources "")
    endif()
endif()
list(TRANSFORM sources PREPEND "${pkg}/")
add_library(_native MODULE ${sources} cache/bindings.cpp)
target_include_directories(_native PRIVATE "${pkg}" "${PY_INCLUDE}" "${BIND_INCLUDE}")
target_compile_options(_native PRIVATE -O2 -fvisibility=hidden
    "-ffile-prefix-map=${pkg}=." "-ffile-prefix-map=${BIND_INCLUDE}=pybind11"
    "-ffile-prefix-map=${PY_INCLUDE}=python")
target_link_options(_native PRIVATE -undefined dynamic_lookup -Wl,-x)
set_target_properties(_native PROPERTIES PREFIX "" SUFFIX "${PY_EXT}"
    CXX_STANDARD "${STD}" CXX_STANDARD_REQUIRED ON CXX_EXTENSIONS OFF)
# Optional project-local options, e.g. target_compile_definitions(_native PRIVATE ...).
include("${CMAKE_CURRENT_SOURCE_DIR}/options.cmake" OPTIONAL)
