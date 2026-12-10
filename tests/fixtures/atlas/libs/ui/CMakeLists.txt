set(UI_QT_LIBS Qt6::Widgets Qt6::Gui)
add_library(atlas_ui STATIC src/map_view.cpp)
target_link_libraries(atlas_ui PUBLIC atlas::core ${UI_QT_LIBS})
target_link_libraries(atlas_ui INTERFACE Qt6::Svg)
