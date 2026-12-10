add_executable(atlas-cli main.cpp)
target_link_libraries(atlas-cli PRIVATE atlas::net spdlog::spdlog)

add_custom_target(generate_docs
  COMMAND doxygen ${CMAKE_SOURCE_DIR}/Doxyfile
  COMMENT "Generating \"API\" docs"
)
add_dependencies(atlas-cli generate_docs)
