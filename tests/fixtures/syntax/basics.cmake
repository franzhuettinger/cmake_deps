cmake_minimum_required(VERSION 3.20)
PROJECT(Demo VERSION 1.2.3 LANGUAGES CXX)
Add_Library(core STATIC
    src/a.cpp
	src/b.cpp)
add_executable (app main.cpp)
add_custom_target(only_name)
enable_testing()
set(EMPTY "")
