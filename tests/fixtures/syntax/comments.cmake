# Leading line comment
#[[ A bracket comment
    spanning lines with (parens) and "quotes" ]]
#[==[ another one with ]] inside ]==]
set(A x # comment between arguments
      y #[[ inline bracket comment ]] z)
set(B "not # a comment") # trailing comment
#set(C commented_out)
set(D end)
