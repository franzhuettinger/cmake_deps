cmake_minimum_required(VERSION 3.21)
project(Atlas VERSION 2.4.0 LANGUAGES C CXX)

#[[
  Atlas: sample project for the cmake-deps tests. The layout follows common
  open-source C++/Qt projects: libraries under libs/, applications under
  apps/, helper modules under cmake/ and dependencies in one place.
]]
list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(ProjectOptions)
include(cmake/Dependencies.cmake)
include(GNUInstallDirs)

option(ATLAS_BUILD_TESTS "Build the unit tests" ON)

add_subdirectory(libs)
add_subdirectory(apps)
if(ATLAS_BUILD_TESTS)
  enable_testing()
  add_subdirectory(tests)
endif()
