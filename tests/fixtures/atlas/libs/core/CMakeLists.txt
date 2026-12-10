add_library(atlas_core STATIC
  src/geometry.cpp
  src/tile.cpp
)
add_library(atlas::core ALIAS atlas_core)
target_compile_options(atlas_core PRIVATE ${ATLAS_WARNINGS})
target_link_libraries(atlas_core
  PUBLIC  fmt::fmt
  PRIVATE ZLIB::ZLIB Threads::Threads
)
