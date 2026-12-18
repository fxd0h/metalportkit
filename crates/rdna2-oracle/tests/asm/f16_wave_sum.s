; wave64
	v_lshlrev_b32 v10, 2, v0
	v_cvt_f16_u16 v1, v0
	v_add_f16_dpp v1, v1, v1 dpp8:[1,0,3,2,5,4,7,6]
	v_add_f16_dpp v1, v1, v1 dpp8:[2,2,0,0,6,6,4,4]
	v_add_f16_dpp v1, v1, v1 dpp8:[4,4,4,4,0,0,0,0]
	v_add_f16_dpp v1, v1, v1 row_mirror row_mask:0xf bank_mask:0xf bound_ctrl:1
	v_permlanex16_b32 v2, v1, 0, 0
	v_add_f16 v1, v2, v1
	v_readlane_b32 s6, v1, 0
	v_readlane_b32 s7, v1, 32
	v_mov_b32 v4, s6
	v_add_f16 v1, s7, v4
	v_cvt_f32_f16 v1, v1
	global_store_dword v10, v1, s[0:1]
	s_endpgm
