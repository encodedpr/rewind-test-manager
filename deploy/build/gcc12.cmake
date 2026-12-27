# Debian GCC 12 already diagnoses these POSIX builtins, as GCC 13 does upstream.
function(gcc12_options)
    if(TARGET ucrtbase_winetest)
        target_compile_options(ucrtbase_winetest PRIVATE
            -fno-builtin-execv -fno-builtin-execve -fno-builtin-execvp)
    endif()
    if(TARGET atl_apitest)
        # Keep the diagnostic for the intentional CString::Right(-40) test.
        set_property(SOURCE modules/rostests/apitests/atl/CString.cpp
            TARGET_DIRECTORY atl_apitest APPEND PROPERTY COMPILE_OPTIONS
            -Wno-error=stringop-overflow)
    endif()
endfunction()
cmake_language(DEFER CALL gcc12_options)
