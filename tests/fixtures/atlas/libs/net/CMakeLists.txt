add_library(atlas_net SHARED src/client.cpp)
add_library(atlas::net ALIAS atlas_net)
target_link_libraries(atlas_net
  PUBLIC  atlas::core
  PRIVATE PkgConfig::CURL nlohmann_json::nlohmann_json
          $<$<PLATFORM_ID:Windows>:ws2_32>  # generator expression: ignored
)
if(WIN32)
  target_link_libraries(atlas_net PRIVATE crypt32)
endif()
