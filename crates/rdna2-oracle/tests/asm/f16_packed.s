; wave64
	v_lshlrev_b32 v10, 2, v0
	v_cvt_f16_f32 v1, 1.0
	v_pk_add_u16 v2, v0, 0x10001
	v_cvt_f32_f16 v3, v1
	global_store_dword v10, v1, s[0:1]
	global_store_dword v10, v2, s[0:1] offset:256
	global_store_dword v10, v3, s[0:1] offset:512
	s_endpgm
