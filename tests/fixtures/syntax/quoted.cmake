set(Q1 "plain text")
set(Q2 "escaped \"quotes\" and backslash \\")
set(Q3 "tab\there\nnewline\rcr")
set(Q4 "keeps list separator a\;b and ; plain")
set(Q5 "dollar \${NOT_A_VAR} and ${A_VAR}")
set(Q6 "line one
line two")
set(Q7 "continued \
line")
set(Q8 "# not a comment ( not a paren )")
set(Q9 "")
message(STATUS "Install configuration: \"${CMAKE_INSTALL_CONFIG_NAME}\"")
set(Q10 "after multi-line strings")
