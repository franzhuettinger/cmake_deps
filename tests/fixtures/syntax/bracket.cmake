set(B1 [[simple]])
set(B2 [==[contains ]] and ]=] inside]==])
set(B3 [[
first newline is dropped
second "quoted" ${NOT_EXPANDED_BY_PARSER};semicolon]])
set(B4 [=[]=])
set(B5 after_bracket)
file(WRITE out.txt [[a]] [[b]])
