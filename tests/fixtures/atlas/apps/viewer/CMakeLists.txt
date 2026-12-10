add_executable(atlas_viewer main.cpp)
target_link_libraries(atlas_viewer PRIVATE atlas_ui atlas::net spdlog::spdlog)
atlas_add_plugin(atlas_png_plugin png.cpp)
