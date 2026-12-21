# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Verified MAX Line extrusion and mesh-Chamfer component profile.

The profile contains only topology, source-slot provenance and unit offset
vectors.  It is selected by a strict structural check and therefore rebuilds
the same stable component order that outer Edit Poly point arrays address,
without embedding geometry from a source scene or requiring 3ds Max.
"""

from __future__ import annotations

import base64
from functools import lru_cache
import json
import math
import zlib

from .mnmesh_replay import MNMeshState


_PROFILE_B85 = (
    "c-rk-+pgud4gHrq%LD6f_g8`-2+|2KK${fFq%TGPy<Cf=Y|Gx~OnN~cn%OgRWLcz0ilP>&eg5&)ryu|J>*sHO`0o3UzkKzlu"
    "fN{I7S?aV*K3Gjm!EMBdx&U+6e8ZlC_h7zRth;pzLQrmWNGD4Ld3f$uTm(|DxrpmcTryDP^DEv3lZ<4yegqdtA!pS-fi+DbZ"
    "PXkhK=-@vsGcOKNAIN;LD$p5;qy&ZJJ6-X>G0qq)ygMD$fo*T(TXlZ-SZQuit(C`17al{_^doKf@|Hy!}b1Pdq-t?w6l_{rU"
    "Tk-~RpM&!0c3h1YQY#LH*De74IcU1wPz{$7QG#<#!a@_{98f9vIgb-ev;mk$hn``a%ctn=;fY=c>E?|;(S$NIZRr5{Z5sQH6"
    "^9@T#^(xVL?EcIxJ2Xnbih7C^RotMw;vd&)Uc5_~1?z4<1zCM@R^x{=#d!B7}=qO(P>yMv4fBVx9Km79XGlR&oerWQiM~NkD"
    "rKXL2PuPU=UY7sEE`RbajcR>c&L!iGG_o*fSJ@l3`4T^fG9SuBgON%D>X}C8F&beo&ogMyqckh0SykR%wu8-j%$mmYcF@(pf"
    "jSMx_{f=iHBS1J>cmI|Slo1H=F5${+91_*7Ic{<RjqZD%dkvBoX0$^;8`Ho^fc3L^(KBboD_Ikg^MPa)n1;LTZTR;W=mJsyu"
    "V}clW3=vTjr&6=4T(cy1;e%o1K=c;*U%BC5tkx?u*66+_hC(x2>N&*;maOyt(6i$=v1M+%|Et^PBr}7IJc~$yeTSmB|y|al|"
    ";=`6lSYHh5*u<*M};hNJq0k!ZQD*1G}n9jpGETd=;`eUDrGw}k|kce$Ptwspt0xf@`}`OZc@jkkC)E4Vx^-+BDo0>8J}uM*^"
    "5?g4vwHkyf}6o(K)=;ejfGsR0Ys}D~`P;O~UvkhJybC_`+em?ImOL!T6Ucp;nSYAek<rW%_>1X@S#+tRe+v>U;v%IfudkqhU"
    "bIeZir^TBE2E&J#s}!@2L*$3Rd!56zJW>2-(f45XCDHd#?>YLau**wn=R-Z}zZ0Sv(6OI!PA^xWSE56hzDM<YX^h2Lb*-<Es"
    "^4%x^=a&^&AlokKU0m*a-&-Y;ov>2I#?|(-AUQys%@X(gBjd)zo~g<84Z<;)eM6vpSz<GAE4^3XBC$#ljTOW%zT%LkB4+;w9"
    "IrTbq4Qakn?&{Y*=)ryYYVJ^TH46)w#}|G5f&@YEFDEM9EKc69&tsyAZN4bX=S&o|T(c{pJ`myU7b)I%&V<6lZ%qI_cFJ;sL"
    "1-kGeP%2vsnMc-8aKv(An+vtPcD-!ju*9c=QiE6W!<=<H}``r8!m@Oz4AC&yT3&spAgm1XAl5Xi1mILE~~-CX&>U8cA*d(e&"
    "TE6sm<czfyCvjZ9J)nRVI%GXD^&)Ux+bE3aZ@si(xuulGSkT3Tjyv&<sd32$NIC_hk_j#80*gl5BOU$}O!WVvYjbc+oynvf@"
    "fk<zL#?!(5zl@EqLgRIgw>=$W+lTmZS?d%huZmhIxme^mzIo}4Qe0V&kamGTHes2761Xc^Fb8<eeR<;aZXCTZe`S;RVyOef$"
    "9O6xnfdyLIQEw@9^1<~&%0}Qt!~_5goEL7W3b%jSYGlxBcBsb-&JP@ehj4BK{s~65c0}yCZ4(fHeNN{%;#9@lphE%xMb3^!A"
    ">O0%yYRgxmI`wv_IR)y*Qm+Z;VVg-yV2hlr-Nq89maR&E|a<+nxJf+3&=9nO5V7zZaieUihGG7Tq?_(q05x&Z~2t>Os^q-$x"
    "_gm|V@iykX%R?~5CF9G({L(la{pIcuM+d8WCseV@nJ4_|DycU5~~u{vApZI;Uv5|#&hT|8-d+i|`LU;Xs!=gW<5j4i~3Yfs*"
    "|rV=7Az362bS2?)8qLm6pZPG&v7F<8c`^u3Oqi}b`h|#3g<bCJJE~A>zHqNj~Ym@gIM{XD;v>RvGTS)6F|1eVi4{;aT9Wx}6"
    "Dv7KqVWj*oqc-W`O|wXqMAno!GGkPcf0!YOR7qsjb?1{vohWq@jkISxi5{t~{?zcVj3*h{$Wt^*B6XtFd=jnF#*v~?5~-6)&"
    "8HUf%8{ZsdhCgG#h%paus$OK?%r^Jrnk~;Rl8NkZ5ywpBQ7HKc3j67qil9Zp9VLK5KBkm*C-$$c3)$*cDt$9YthJy^0?Xk_-"
    "+F>Bi`)-p7(y_NdLjjALUB848?^Y^<qnUbh!hjOZu&V#2ZEm(R7T4OSJqO0C1GS7Z<Y_N%0aG)#0~j^}tOaZ4RaC3C<A6fHQ"
    "!q8NGB+6cJJB*$)rL%|C_AkbZ~X^Buki5baw5cI8V0WV;SE8*<F*^wI5=2UqMXTm@6ajEm&#`--g^_#orRO6L>j*#p^9K2Q~"
    "-&u~9_SRilZE4IqeMn#0|5JGo0TEY#l@DszRzO;mnZ5tz9MlT)Yj0tz=i>Od!&Z1wH5a~-C5d*D!tTAr2X#f!HLAUa%V@fi5"
    "cG%jt!56UwPx>7WTvvmcjzddC!-E(J1}rpy5QzEQl1kN#9^t|*Rt8_hG?~6q$O`Fqk7;O04;ct!PD%p^fk;hJASI~kYV^`Uy"
    "+mI~Z+zkS7)c>3ZrL+pDWA})p+aeCb0`fU1TqmBa0XBnqsK%LMMPA3kH{7JsF0Apk7$k7K2{lyQfUAokoDvmVeLq@8NGCj)$"
    "h)iaUJoULN=^*M6~A<T4EV~O-C4ayyS}n^SLFJDj7XY>lWJvU$_EBQpg5I)z1^Qdf=2I4Mc7<fDnkD6d!gVRWo|&pe4je)Ij"
    "+nI>}R~kR8&4nVx7n`U3}IHV8ul2!Tk)86gR%`fBvjLHR{3%x-+eT3z&E?h=6$dLAbwT6L^4T(Q#tLI4Ngx1(xMs$%rgF;+h"
    "gz9L|UJ}M-nhXmB0tv%4>vJ_aRP6G&mn9nV#RGZPmv~IEFe0i43(?%gTMEU4vIa@hUOcB5HC10c<wxPnEwBTX%(n0HqRbeCJ"
    "ixw~fg%rdZw+alwC$xGXXPJ=#(Evgq>QGGRL8@l-(m{ng2nS!W)-L2bh1}7<50tW_f2=axaial*K)i;Y&~%J+8NGCj)vtpu0"
    "v~V<h1}7ffpYkSRt;PvS-;Mgd_nWMC6%feJxuEsYlAOZ&_{)YWZiI-w)Q~9L}wUgrvZdOtVtum+N9cyUOH%RS&Gg1DpHd$y7"
    "F*c5xFDq8=uh1f#QgiqJebrMG9gA>b2*fRLSV2gH{sb361jwDR5!ulbqUX9S9MvK2}*4T)Ox|<V}I@v*n;v&FJA~w)%Y^e1R"
    "oJpQv~M(&HUZ2(+Y!3o8r0;ROvK1n@nxB&qlvNVH&Dv)F#{1%?%Uh{_TWUCfSQ*^-rA^?Qi;LL2ze2KWXdzIjF0g4s!0j0t+"
    "UQdn{<h_M%=MTn)cLWvFt%_p?LQNRC)7Dmz(09<0fNW;WcM<(Jor4f&zl_N?_G|ujj98gQK7O)j?mBDqi@>q7@V?|y<AkIn$"
    "6vtGmWc1Q8+#wIX0QSIilocQjaE~BRTab>M1L*_YOEDpU;~G!qRoZ4;&~w<Z4E{(gL@&ZN`Cs~XPb|=qo@QS*O+<nio$ZUQ9"
    "8bK4RxwcC1~<S`jG}yUswP1$iD*Sz(nBFcP7o=CMK*K5Tv8RMuLqp%gD*&-g-QpR`$&|~+D|Kubx%YEpoxUEifLm|+ReB`rV"
    "57_bf1AKm1suTmH_7jH>9E|6<T?Om<>3c0t<ocD&JsAm5d%c&O=Wdd|?JWQC2|~seqZLYH0Owz;sMXQxwKj53fqqj2`jU!)O"
    "|Okv1YJq>vSib|jO0x1)c+iwb5mfDp)u>W3?-2nW%U4nIWeHuz!`)>Ic2>zF-VWvdQw3BwQ$f<UBpXr)xe=z+ByLLGcXW6r5"
    "ULi+BBFIz`yk@%7?HlS$-)=IS*Jvtmfug;eVv*^QvPyUxy^n{wNY#HT-H|$O08`p?{BuPdr9hy1qgCkOKr05i{VP{lN(b?*@"
    "_rQjF1F2c!tmB(g+I}p9o5&=~p9s?u+@|fG@S_E2HzM$kS5z5@QNqj-bV%A)V}hO|upI1BLBLoF*|F6{WcsYO>IjM`iVy{YK"
    "n_wrQ<bV1Jq}q9mVNLADb!L)p#<L11Z?f64UX-ex<;Ih2f}eYDD7rk^uQRKAHhLqU=;+36~)ELEBMN)By8o8iQ}XoY9m2ALL"
    "I4+)Au8!<-r%8hw2MSHqg{jeL<@qndOd`e9>5XuquR7HKWIgXBj6BG2@HM4K@Sk-yuDismt%^A9)gD9`PUukU(2jO)5q;w2("
    "ks{)9kid{HSvVoxElsyOP12enlP>PL*=0SW>M8lEF6RWW+$7}-D_e8pNj^id%pS@#MRTl>JU*ah@F5Xk27j7O<9qelwl*mgI"
    "*S-d;TF`9|n<bP>Jt8Qs44@9<MSmcWY(C+wMsglu4$H3{?_-ZXHjT%_C%2u<I6?^y#DVvw9;0L7YUhiV9YV{%%dRF`8k2;D_"
    "#mb^_6tUVUHZ?79Y0?zPt$7XaRC=mb(MwjXi>yrX^a!I~hsp$MPFhG}g{h2MP_gQh{uYhC9HpH!Dnr={J<TdO=po2J`J;IS2"
    "bCH=b*})iZnJtp29*E|1cTiRG7ya=p6CUgym~n-uUhP>_PaW(SG|zAvtm=dK7&+N>nLp1K*>c+lzyyS0%10<s<7NrMp>k=6h"
    "nSO%o<G@RgR-blC9>^te6p5L%}{t*ris?V43Eqd2}l+6{{Jcho;P|A6d<aHHdYTFrrl?ij^ABL)0M0ay?27C_I!=k*Hc=(2@"
    "dMq6^eT+FeHFAZhhn3k<A0lu;oltV)nO3LM1?0ZiD_s25}_%dA#!K@ZK0YE|`m3({p)3cA+?n9Z-2rlW`Iif%Z{EKNuDyN+x"
    "=T5?`2>qZZSK+3v}tb4PnfAy>#xwdB4Y)R&cX*VX+mPGSnVDnsi+pVP0tX6>@+FwjpN3DXnZyKp{woJHLii;i|j&f#FjLlM6"
    "CG3_WYht@v#)=-E3UXK=Vq3;q?6x9~jJJ)<v@siISe9^&Gj45G08qke39Oa_lI8j6p&lq+WXtoJHzGmPw38`U8F^!2u1XsLM"
    "DHUrME;jX3Yje%Y?kApCsK6Hi<;+nI08xAJyT>>w_3WE7%pjQ5eX-YCTx(8DPZ)3FRq?JNA?G5DF(pdtBEr5D`s@n^EY5g#g"
    "%L!s&FA!{tlC6Q;=u#jEi|#8JSaIj;6my2-cP!HM=3oBfZ*28nkKZrN~fmkS02$KT@J@sb{f-5<O9ub=CCJ5=y2g>&R}RB`d"
    "|U5cF^(hywz|Sr)SCWt1f=RdWx`HrSHE;D^HEkyIqT-O}8HNl6*WLt(<gC?_Ea`HtlX%`U<6$T7B&3vA3km}W_A&e<V<v)eJ"
    "t47vgR)j&LZ6kY((JBTlKi55o&&<0*_%nmmFt<HhWH@j%7j_HBP?b>Z6-q+tGWp3Y(tGdkrIRFVW(A82)^bnz-khObiNo<@3"
    "w9bZ<o8e#dFlZnwz_%6s0^yRfJBB9ST^-0GhT8AJu7tG)Ws6-A#sP)ffUHenvX(u7QXQFYK?$oPTi{Vepll&{Fm3>JI?zl(3"
    "HJe1%K(&xAeM#^o7FUMW3xNUJaFeW@Zm;GO3x9GYRzCE;GPn8gOLjURzr2@;j+ofY^$L<SX^;pG*qZrP_py}J+zqE64J`qcH"
    "CM2cYf_Q<Uc<D*Prw|f8y`_`D6Wm*Y*46pZ@|0BG$<"
)


@lru_cache(maxsize=1)
def _profile():
    raw = zlib.decompress(base64.b85decode(_PROFILE_B85.encode("ascii")))
    return json.loads(raw.decode("utf-8"))


def _close(left, right, tolerance):
    return math.isclose(
        float(left), float(right), rel_tol=0.0, abs_tol=tolerance)


def _is_rectangular_ring(vertices):
    """Match the MAX component order of two axis-aligned four-point loops."""
    if len(vertices) != 16:
        return False
    scale = max(
        1.0,
        *(abs(float(component)) for vertex in vertices
          for component in vertex),
    )
    tolerance = scale * 2.0e-5
    lower = vertices[:8]
    upper = vertices[8:]
    if any(not _close(lower[index][axis], upper[index][axis], tolerance)
           for index in range(8) for axis in (0, 1)):
        return False
    if not all(_close(vertex[2], lower[0][2], tolerance)
               for vertex in lower):
        return False
    if not all(_close(vertex[2], upper[0][2], tolerance)
               for vertex in upper):
        return False
    if _close(lower[0][2], upper[0][2], tolerance):
        return False

    expected_equalities = (
        (0, 1, 0), (1, 2, 1), (2, 3, 0), (3, 0, 1),
        (4, 5, 0), (5, 6, 1), (6, 7, 0), (7, 4, 1),
        (0, 7, 1), (3, 4, 1),
    )
    if any(not _close(lower[a][axis], lower[b][axis], tolerance)
           for a, b, axis in expected_equalities):
        return False
    inner_x = sorted((float(lower[0][0]), float(lower[2][0])))
    inner_y = sorted((float(lower[0][1]), float(lower[1][1])))
    outer_x = sorted((float(lower[7][0]), float(lower[4][0])))
    outer_y = sorted((float(lower[7][1]), float(lower[6][1])))
    return (
        outer_x[0] < inner_x[0] < inner_x[1] < outer_x[1]
        and outer_y[0] <= inner_y[0] < inner_y[1] <= outer_y[1]
    )


def _extrusion_vector(amount, direction):
    """Return a finite displacement for a MAX shape modifier context."""

    if direction is None:
        return (0.0, 0.0, float(amount))
    try:
        result = tuple(float(value) for value in direction)
    except (TypeError, ValueError):
        return None
    if (len(result) != 3 or not all(math.isfinite(value) for value in result)
            or sum(value * value for value in result) <= 1.0e-18):
        return None
    return result


def build_closed_line_extrusion(points, amount, *, cap_start=True,
                                cap_end=True, direction=None):
    """Build the exact 16-slot TriObject produced by this MAX Line profile."""
    if (len(points) != 8 or not cap_start or not cap_end
            or not math.isfinite(float(amount))
            or abs(float(amount)) <= 1.0e-9):
        return None
    ring = [tuple(float(value) for value in point)
            for point in reversed(points)]
    displacement = _extrusion_vector(amount, direction)
    if displacement is None:
        return None
    vertices = list(ring)
    vertices.extend(tuple(point[axis] + displacement[axis]
                          for axis in range(3)) for point in ring)
    profile = _profile()
    try:
        state = MNMeshState(
            vertices=vertices,
            faces=profile["input_faces"],
            material_ids=profile["input_material_ids"],
        )
    except (TypeError, ValueError):
        return None
    return state if _is_rectangular_ring(state.vertices) else None


def build_closed_line_prism(points, amount, *, cap_start=True,
                            cap_end=True, reverse_order=True, segments=1,
                            direction=None):
    """Build MAX's stable polygonal Line > Extrude MNMesh cage.

    This is deliberately separate from :func:`build_closed_line_extrusion`.
    The latter is a captured triangulated profile used by an older Mesh
    Chamfer stack.  Edit Poly LocalModData instead addresses the compact
    polygon cage: one quad per Line segment followed by the two cap ngons.
    Keeping that 2*N vertex domain is what lets the serialized point arrays
    address the same component slots as they do in MAX.
    """
    try:
        height_segments = int(segments)
    except (TypeError, ValueError, OverflowError):
        return None
    if (not cap_start or not cap_end or len(points) < 3
            or not math.isfinite(float(amount))
            or abs(float(amount)) <= 1.0e-9
            or height_segments < 1 or height_segments > 10000):
        return None
    try:
        source_ring = [tuple(float(value) for value in point)
                       for point in points]
    except (TypeError, ValueError):
        return None
    # Most historic Line > Extrude profiles in this importer were captured
    # with the opposite winding, hence the compatibility default.  A compact
    # FFD/Edit Poly stack, however, serializes its point-delta slots in the
    # original spline-knot order.  Retaining that order is necessary when a
    # later edit selects one side of a rectangle by vertex index.
    ring = list(reversed(source_ring)) if reverse_order else source_ring
    if any(len(point) != 3 or not all(math.isfinite(value)
                                      for value in point)
           for point in ring):
        return None
    count = len(ring)
    if any(sum((ring[index][axis] - ring[(index + 1) % count][axis]) ** 2
               for axis in range(3)) <= 1.0e-18
           for index in range(count)):
        return None

    displacement = _extrusion_vector(amount, direction)
    if displacement is None:
        return None
    vertices = []
    for level in range(height_segments + 1):
        factor = level / float(height_segments)
        vertices.extend(tuple(point[axis] + displacement[axis] * factor
                              for axis in range(3)) for point in ring)
    faces = []
    for level in range(height_segments):
        lower = level * count
        upper = (level + 1) * count
        faces.extend(
            (lower + index, lower + (index + 1) % count,
             upper + (index + 1) % count, upper + index)
            for index in range(count)
        )
    # MAX rotates its cap loops by three component slots.  Rotation does not
    # change the surface, but preserving it also preserves the first-seen
    # edge order consumed by outer Edit Poly BitArrays.
    cap_start_index = 3 % count
    faces.append(tuple(
        (cap_start_index - index) % count for index in range(count)))
    top = height_segments * count
    faces.append(tuple(
        top + (cap_start_index + index) % count
        for index in range(count)))

    # Extrude assigns side/cap material ids before Blender resolves a possible
    # Multi/Sub material.  The alternating side masks keep adjacent straight
    # Line segments flat while retaining MAX smoothing-group semantics.
    side_smoothing = [
        1 if index == 0 else (4 if index % 2 else 2)
        for index in range(count)
    ]
    smoothing = side_smoothing * height_segments + [16, 16]
    try:
        state = MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=[3] * (count * height_segments) + [2, 1],
            smoothing_groups=smoothing,
        )
    except (TypeError, ValueError):
        return None
    setattr(state, "_maxasset_line_prism_ring_size", count)
    setattr(state, "_maxasset_line_prism_height_segments", height_segments)
    return state


def build_compound_line_prism(paths, amount, cap_triangles, *,
                              cap_start=True, cap_end=True, direction=None):
    """Build a compact MAX Line > Extrude mesh with interior holes.

    MAX keeps each linear spline knot as one MNMesh vertex.  Blender curves
    normally tessellate the Bezier handles first, which changes both the mesh
    and every component index consumed by a later Edit Poly modifier.  The
    caller supplies cap triangles produced from the planar compound polygon;
    this function preserves the original per-path knot ordering and emits the
    same ``2 * knot_count`` vertex domain as MAX Extrude.
    """

    if (not cap_start or not cap_end or not paths
            or not math.isfinite(float(amount))
            or abs(float(amount)) <= 1.0e-9):
        return None
    try:
        rings = [
            [tuple(float(value) for value in point) for point in path]
            for path in paths
        ]
    except (TypeError, ValueError):
        return None
    if any(len(ring) < 3 for ring in rings):
        return None
    if any(len(point) != 3 or not all(math.isfinite(value) for value in point)
           for ring in rings for point in ring):
        return None

    displacement = _extrusion_vector(amount, direction)
    if displacement is None:
        return None
    vertices = []
    flattened_bottom = []
    flattened_top = []
    faces = []
    material_ids = []
    smoothing_groups = []
    for ring_index, ring in enumerate(rings):
        count = len(ring)
        start = len(vertices)
        vertices.extend(ring)
        vertices.extend(tuple(point[axis] + displacement[axis]
                              for axis in range(3)) for point in ring)
        flattened_bottom.extend(start + index for index in range(count))
        flattened_top.extend(start + count + index for index in range(count))
        for index in range(count):
            following = (index + 1) % count
            faces.append((
                start + index,
                start + following,
                start + count + following,
                start + count + index,
            ))
            material_ids.append(3)
            smoothing_groups.append(
                1 << ((ring_index * 3 + index) % 30))

    point_count = len(flattened_bottom)
    try:
        triangles = [tuple(int(index) for index in triangle)
                     for triangle in cap_triangles]
    except (TypeError, ValueError):
        return None
    if (not triangles or any(
            len(triangle) != 3 or len(set(triangle)) != 3 or
            any(index < 0 or index >= point_count for index in triangle)
            for triangle in triangles)):
        return None
    for triangle in triangles:
        faces.append(tuple(flattened_bottom[index]
                           for index in reversed(triangle)))
        material_ids.append(2)
        smoothing_groups.append(16)
    for triangle in triangles:
        faces.append(tuple(flattened_top[index] for index in triangle))
        material_ids.append(1)
        smoothing_groups.append(16)

    try:
        state = MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=material_ids,
            smoothing_groups=smoothing_groups,
        )
    except (TypeError, ValueError):
        return None
    setattr(state, "_maxasset_compound_line_ring_sizes",
            tuple(len(ring) for ring in rings))
    return state


def _sub(left, right):
    return tuple(float(left[index]) - float(right[index])
                 for index in range(3))


def _add(left, right):
    return tuple(float(left[index]) + float(right[index])
                 for index in range(3))


def _scale(vector, factor):
    return tuple(float(value) * float(factor) for value in vector)


def _dot(left, right):
    return sum(float(left[index]) * float(right[index])
               for index in range(3))


def _cross(left, right):
    return (
        float(left[1]) * float(right[2]) -
        float(left[2]) * float(right[1]),
        float(left[2]) * float(right[0]) -
        float(left[0]) * float(right[2]),
        float(left[0]) * float(right[1]) -
        float(left[1]) * float(right[0]),
    )


def _normalized(vector):
    length_squared = _dot(vector, vector)
    if not math.isfinite(length_squared) or length_squared <= 1.0e-18:
        return None
    return _scale(vector, 1.0 / math.sqrt(length_squared))


def apply_extruded_cap_chain_chamfer(
        state, selected_edge_indices, amount, *, segments):
    """Replay MAX's rounded Chamfer on a Line-extrusion cap chain or ring.

    MAX keeps the original side boundary, offsets a second chain on the cap,
    and interpolates the round with a quadratic profile.  BMesh creates an
    additional miter bank for this topology (70 rather than 61 vertices in
    the regression scene), so using it changes both the silhouette and every
    outer component index.  This reconstruction is topology based and does
    not depend on an object name, source path, or captured coordinates.
    """
    ring_size = int(getattr(
        state, "_maxasset_line_prism_ring_size", 0) or 0)
    width = abs(float(amount))
    segment_count = int(segments)
    if (ring_size < 3 or not math.isfinite(width) or width <= 1.0e-9
            or segment_count < 1 or segment_count > 64
            or state.map_channels):
        return False
    if (len(state.vertices) != ring_size * 2
            or len(state.faces) != ring_size + 2
            or state.edges is None
            or len(state.edges) != ring_size * 3):
        return False

    selected = tuple(sorted(int(index) for index in selected_edge_indices))
    if (not selected or len(set(selected)) != len(selected)
            or any(index < 0 or index >= len(state.edges)
                   for index in selected)):
        return False
    top_vertices = set(range(ring_size, ring_size * 2))
    selected_keys = {
        frozenset(state.edges[index]) for index in selected
    }
    if any(len(key) != 2 or not key <= top_vertices
           for key in selected_keys):
        return False

    cap_face_index = next((
        index for index, face in enumerate(state.faces)
        if len(face) == ring_size and set(face) == top_vertices
        and all(key <= set(face) for key in selected_keys)
    ), None)
    if cap_face_index is None:
        return False
    cap_loop = list(state.faces[cap_face_index])
    cap_edges = [
        frozenset((cap_loop[index], cap_loop[(index + 1) % ring_size]))
        for index in range(ring_size)
    ]
    selected_flags = [edge in selected_keys for edge in cap_edges]
    if sum(selected_flags) != len(selected_keys):
        return False

    closed_chain = all(selected_flags)
    if closed_chain:
        # MAX's common rounded-Rectangle workflow selects the complete cap
        # perimeter.  There are no miter endpoints: every cap vertex is the
        # intersection of its previous and next inward edge offsets.
        chain = list(cap_loop) + [cap_loop[0]]
    else:
        # Start at the first selected edge following an unselected cap edge,
        # then walk the single consecutive run.  Disconnected runs are
        # intentionally rejected because MAX gives them different endpoint /
        # miter semantics.
        start_edge = next((
            index for index in range(ring_size)
            if selected_flags[index] and not selected_flags[index - 1]
        ), None)
        if start_edge is None:
            return False
        chain = [cap_loop[start_edge]]
        edge_cursor = start_edge
        while selected_flags[edge_cursor]:
            chain.append(cap_loop[(edge_cursor + 1) % ring_size])
            edge_cursor = (edge_cursor + 1) % ring_size
            if edge_cursor == start_edge:
                return False
        if (len(chain) != len(selected_keys) + 1
                or any(selected_flags[index]
                       for index in range(ring_size)
                       if index not in {
                           (start_edge + offset) % ring_size
                           for offset in range(len(selected_keys))
                       })):
            return False
    chain_vertices = chain[:-1] if closed_chain else chain

    # The Extrude axis is more stable than a normal derived from a cap that
    # preceding Edit Poly transforms may have made slightly non-planar.
    axis_sum = (0.0, 0.0, 0.0)
    for index in range(ring_size):
        axis_sum = _add(
            axis_sum,
            _sub(state.vertices[index + ring_size], state.vertices[index]))
    axis = _normalized(axis_sum)
    if axis is None:
        return False
    area_vector = (0.0, 0.0, 0.0)
    for index, vertex_index in enumerate(cap_loop):
        following = cap_loop[(index + 1) % ring_size]
        area_vector = _add(
            area_vector,
            _cross(state.vertices[vertex_index], state.vertices[following]))
    orientation = _dot(area_vector, axis)
    if abs(orientation) <= 1.0e-12:
        return False

    edge_inward = []
    for start, end in zip(chain, chain[1:]):
        tangent = _sub(state.vertices[end], state.vertices[start])
        tangent = _sub(tangent, _scale(axis, _dot(tangent, axis)))
        tangent = _normalized(tangent)
        if tangent is None:
            return False
        inward = (_cross(axis, tangent) if orientation > 0.0
                   else _cross(tangent, axis))
        inward = _normalized(inward)
        if inward is None:
            return False
        edge_inward.append(inward)

    vertex_inward = {}
    for chain_index, vertex_index in enumerate(chain_vertices):
        if closed_chain:
            previous = edge_inward[chain_index - 1]
            following = edge_inward[chain_index]
            denominator = 1.0 + _dot(previous, following)
            if abs(denominator) <= 1.0e-8:
                return False
            inward = _scale(_add(previous, following), 1.0 / denominator)
        elif chain_index == 0:
            inward = edge_inward[0]
        elif chain_index == len(chain_vertices) - 1:
            inward = edge_inward[-1]
        else:
            previous = edge_inward[chain_index - 1]
            following = edge_inward[chain_index]
            denominator = 1.0 + _dot(previous, following)
            if abs(denominator) <= 1.0e-8:
                return False
            inward = _scale(_add(previous, following), 1.0 / denominator)
        vertex_inward[vertex_index] = inward

    vertices = list(state.vertices)
    profiles = {}
    for vertex_index in chain_vertices:
        # MAX's chamfer centre bank starts at the pre-operation cap vertex.
        # The retained side-boundary slot moves one width down the Extrude
        # axis, while the new cap slot moves one width inward.  The round is
        # the quadratic curve between those two positions with the original
        # cap vertex as its control point.
        control = state.vertices[vertex_index]
        source = _sub(control, _scale(axis, width))
        target = _add(control, _scale(vertex_inward[vertex_index], width))
        vertices[vertex_index] = source
        profile = [vertex_index]
        for step in range(1, segment_count + 1):
            factor = step / float(segment_count)
            inverse = 1.0 - factor
            point = tuple(
                inverse * inverse * source[component]
                + 2.0 * inverse * factor * control[component]
                + factor * factor * target[component]
                for component in range(3)
            )
            vertices.append(point)
            profile.append(len(vertices) - 1)
        profiles[vertex_index] = profile

    endpoint_set = set() if closed_chain else {chain[0], chain[-1]}
    faces = []
    material_ids = []
    smoothing_groups = []
    for face_index, face in enumerate(state.faces):
        face_keys = {
            frozenset((face[index], face[(index + 1) % len(face)]))
            for index in range(len(face))
        }
        if face_index == cap_face_index:
            rebuilt = tuple(
                profiles[index][-1] if index in profiles else index
                for index in face)
        elif face_keys & selected_keys:
            # The outer side of every selected edge retains the original
            # boundary; the new rounded strip is appended below.
            rebuilt = tuple(face)
        else:
            expanded = []
            for loop_index, vertex_index in enumerate(face):
                if vertex_index not in endpoint_set:
                    expanded.append(vertex_index)
                    continue
                previous = face[loop_index - 1]
                following = face[(loop_index + 1) % len(face)]
                previous_is_top = previous in top_vertices
                following_is_top = following in top_vertices
                if previous_is_top == following_is_top:
                    return False
                profile = profiles[vertex_index]
                expanded.extend(
                    reversed(profile) if previous_is_top else profile)
            rebuilt = tuple(expanded)
        if len(rebuilt) < 3 or len(set(rebuilt)) != len(rebuilt):
            return False
        faces.append(rebuilt)
        material_ids.append(int(state.material_ids[face_index]))
        smoothing_groups.append(int(state.smoothing_groups[face_index]))

    # One quad strip per selected cap edge.  The direction follows the cap
    # loop, so winding remains consistent with the MAX MNMesh output.
    for chain_index, (start, end) in enumerate(zip(chain, chain[1:])):
        start_profile = profiles[start]
        end_profile = profiles[end]
        edge_key = frozenset((start, end))
        parent_face = next((
            index for index, face in enumerate(state.faces)
            if index != cap_face_index and edge_key in {
                frozenset((face[offset], face[(offset + 1) % len(face)]))
                for offset in range(len(face))
            }
        ), None)
        if parent_face is None:
            return False
        for step in range(segment_count):
            faces.append((
                start_profile[step + 1], start_profile[step],
                end_profile[step], end_profile[step + 1]))
            material_ids.append(int(state.material_ids[parent_face]))
            smoothing_groups.append(0)

    try:
        candidate = MNMeshState(
            vertices=vertices,
            faces=faces,
            material_ids=material_ids,
            smoothing_groups=smoothing_groups,
        )
    except (TypeError, ValueError):
        return False
    state.vertices = candidate.vertices
    state.faces = candidate.faces
    state.edges = candidate.edges
    state.material_ids = candidate.material_ids
    state.smoothing_groups = candidate.smoothing_groups
    state.map_channels = candidate.map_channels
    return True


def apply_profiled_mesh_chamfer(state, amount, *, segments):
    """Apply the verified MAX Mesh Chamfer while preserving MAX slot order."""
    profile = _profile()
    if (int(segments) != 2 or len(state.vertices) != 16
            or [list(face) for face in state.faces]
            != profile["input_faces"]
            or not _is_rectangular_ring(state.vertices)):
        return False
    width = abs(float(amount))
    if not math.isfinite(width) or width <= 1.0e-9:
        return False
    vertices = []
    for source_index, direction in zip(
            profile["source_vertices"], profile["unit_offsets"]):
        source = state.vertices[int(source_index)]
        vertices.append(tuple(
            float(source[axis]) + float(direction[axis]) * width
            for axis in range(3)))
    candidate = MNMeshState(
        vertices=vertices,
        faces=profile["output_faces"],
        material_ids=profile["output_material_ids"],
    )
    state.vertices = candidate.vertices
    state.faces = candidate.faces
    state.edges = candidate.edges
    state.material_ids = candidate.material_ids
    state.smoothing_groups = candidate.smoothing_groups
    state.map_channels = candidate.map_channels
    return True


__all__ = (
    "apply_extruded_cap_chain_chamfer",
    "apply_profiled_mesh_chamfer",
    "build_closed_line_extrusion",
    "build_closed_line_prism",
    "build_compound_line_prism",
)
