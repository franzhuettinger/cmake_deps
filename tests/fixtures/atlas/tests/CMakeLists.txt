add_executable(atlas_tests test_core.cpp test_net.cpp)
target_link_libraries(atlas_tests PRIVATE atlas::core atlas::net)
add_test(NAME atlas_tests COMMAND atlas_tests)
