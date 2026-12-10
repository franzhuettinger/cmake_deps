include_guard(GLOBAL)

set(ATLAS_WARNINGS -Wall -Wextra -Wpedantic)

# Wrapper functions are not evaluated: targets created inside them stay
# invisible to cmake-deps (documented limitation).
function(atlas_add_plugin name)
  add_library(${name} MODULE ${ARGN})
  target_link_libraries(${name} PRIVATE atlas::core)
endfunction()
