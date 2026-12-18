; wave64
	v_lshlrev_b32 v10, 2, v0
	v_cvt_f32_u32 v1, v0
	v_fma_f32 v1, v1, 0.5, 1.0
	v_cvt_f32_u32 v2, v0
	v_sqrt_f32 v2, v2
	v_floor_f32 v3, v1
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
