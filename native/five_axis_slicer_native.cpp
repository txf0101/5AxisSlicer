#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

#ifdef _OPENMP
#include <omp.h>
#endif

namespace py = pybind11;

namespace {

constexpr double kTwoPi = 6.283185307179586476925286766559;
constexpr double kGoldenRatio = 0.3819660112501051;
constexpr double kInf = std::numeric_limits<double>::infinity();

struct FrustumEdge {
    double h;
    double r;
    double dh;
    double dr;
    double inv_len2;
    bool valid;
};

struct FrustumSegment {
    double first_r;
    double first_h;
    double last_r;
    double last_h;
    double prof_h;
    double prof_r;
    double inv_prof_h;
    FrustumEdge edges[3];
};

std::vector<FrustumSegment> compile_profile(const double* prof_ptr, py::ssize_t n_prof) {
    std::vector<FrustumSegment> segs;
    if (n_prof <= 0) {
        return segs;
    }
    auto add_pair = [&](double r0, double h0, double r1, double h1) {
        FrustumSegment s{};
        s.first_r = r0;
        s.first_h = h0;
        s.last_r = r1;
        s.last_h = h1;
        s.prof_h = h1 - h0;
        s.prof_r = r1 - r0;
        s.inv_prof_h = (s.prof_h != 0.0) ? (1.0 / s.prof_h) : 0.0;
        const double l0 = r0 * r0;
        const double l1 = s.prof_h * s.prof_h + s.prof_r * s.prof_r;
        const double l2 = r1 * r1;
        s.edges[0] = {h0, 0.0, 0.0, r0, l0 > 1.0e-18 ? 1.0 / l0 : 0.0, l0 > 1.0e-18};
        s.edges[1] = {h0, r0, s.prof_h, s.prof_r, l1 > 1.0e-18 ? 1.0 / l1 : 0.0, l1 > 1.0e-18};
        s.edges[2] = {h1, r1, 0.0, -r1, l2 > 1.0e-18 ? 1.0 / l2 : 0.0, l2 > 1.0e-18};
        segs.push_back(s);
    };
    if (n_prof == 1) {
        add_pair(prof_ptr[0], prof_ptr[1], prof_ptr[0], prof_ptr[1]);
    } else {
        for (py::ssize_t i = 0; i + 1 < n_prof; ++i) {
            add_pair(prof_ptr[2 * i], prof_ptr[2 * i + 1], prof_ptr[2 * i + 2], prof_ptr[2 * i + 3]);
        }
    }
    return segs;
}

inline std::pair<double, double> eval_frustum_at(
    const FrustumSegment& s,
    double axial_start,
    double axial_span,
    double radial_const,
    double radial_lin,
    double radial_quad,
    double fraction
) {
    const double height = axial_start + fraction * axial_span;
    const double rad2 = radial_const + fraction * (2.0 * radial_lin + fraction * radial_quad);
    const double radial = rad2 > 0.0 ? std::sqrt(rad2) : 0.0;
    if (height >= s.first_h && height <= s.last_h) {
        const double along = (s.prof_h == 0.0) ? 0.0 : (height - s.first_h) * s.inv_prof_h;
        if (radial <= s.first_r + s.prof_r * along) {
            return {0.0, height};
        }
    }
    double best_d = kInf;
    double best_h = 0.0;
    for (int e = 0; e < 3; ++e) {
        const FrustumEdge& ed = s.edges[e];
        double along = 0.0;
        if (ed.valid) {
            along = ((height - ed.h) * ed.dh + (radial - ed.r) * ed.dr) * ed.inv_len2;
            if (along < 0.0) {
                along = 0.0;
            } else if (along > 1.0) {
                along = 1.0;
            }
        }
        const double ch = ed.h + along * ed.dh;
        const double dist = std::hypot(height - ch, radial - ed.r - along * ed.dr);
        if (dist < best_d) {
            best_d = dist;
            best_h = ch;
        }
    }
    return {best_d, best_h};
}

inline std::pair<double, double> profile_segment_distance_exact(
    const double tip[3],
    const double axis[3],
    const std::vector<FrustumSegment>& segs,
    const double start[3],
    const double end[3]
) {
    const double ox = start[0] - tip[0];
    const double oy = start[1] - tip[1];
    const double oz = start[2] - tip[2];
    const double sx = end[0] - start[0];
    const double sy = end[1] - start[1];
    const double sz = end[2] - start[2];
    const double ax_s = ox * axis[0] + oy * axis[1] + oz * axis[2];
    const double ax_d = sx * axis[0] + sy * axis[1] + sz * axis[2];
    const double rsx = ox - ax_s * axis[0];
    const double rsy = oy - ax_s * axis[1];
    const double rsz = oz - ax_s * axis[2];
    const double rdx = sx - ax_d * axis[0];
    const double rdy = sy - ax_d * axis[1];
    const double rdz = sz - ax_d * axis[2];
    const double r_const = rsx * rsx + rsy * rsy + rsz * rsz;
    const double r_lin = rsx * rdx + rsy * rdy + rsz * rdz;
    const double r_quad = rdx * rdx + rdy * rdy + rdz * rdz;

    double best_d = kInf;
    double best_h = 0.0;
    for (const auto& seg : segs) {
        double lo = 0.0;
        double hi = 1.0;
        double left = lo + (hi - lo) * kGoldenRatio;
        double right = hi - (hi - lo) * kGoldenRatio;
        double d_left = eval_frustum_at(seg, ax_s, ax_d, r_const, r_lin, r_quad, left).first;
        double d_right = eval_frustum_at(seg, ax_s, ax_d, r_const, r_lin, r_quad, right).first;
        for (int it = 0; it < 27; ++it) {
            if (d_left <= d_right) {
                hi = right;
                right = left;
                d_right = d_left;
                left = lo + (hi - lo) * kGoldenRatio;
                d_left = eval_frustum_at(seg, ax_s, ax_d, r_const, r_lin, r_quad, left).first;
            } else {
                lo = left;
                left = right;
                d_left = d_right;
                right = hi - (hi - lo) * kGoldenRatio;
                d_right = eval_frustum_at(seg, ax_s, ax_d, r_const, r_lin, r_quad, right).first;
            }
        }
        if (d_left <= d_right) {
            hi = right;
        } else {
            lo = left;
        }
        const double fracs[3] = {0.0, 1.0, 0.5 * (lo + hi)};
        for (double f : fracs) {
            auto cand = eval_frustum_at(seg, ax_s, ax_d, r_const, r_lin, r_quad, f);
            if (cand.first < best_d) {
                best_d = cand.first;
                best_h = cand.second;
            }
        }
    }
    return {best_d, best_h};
}

inline std::int64_t pack_cell(int ix, int iy, int iz) {
    return (static_cast<std::int64_t>(ix & 0x1FFFFF) << 42)
         | (static_cast<std::int64_t>(iy & 0x1FFFFF) << 21)
         | static_cast<std::int64_t>(iz & 0x1FFFFF);
}

inline double point_segment_distance_sq(
    const double p[3], const double a[3], const double b[3]
) {
    const double sx = b[0] - a[0];
    const double sy = b[1] - a[1];
    const double sz = b[2] - a[2];
    const double len2 = sx * sx + sy * sy + sz * sz;
    double t = 0.0;
    if (len2 > 1.0e-18) {
        t = ((p[0] - a[0]) * sx + (p[1] - a[1]) * sy + (p[2] - a[2]) * sz) / len2;
        if (t < 0.0) {
            t = 0.0;
        } else if (t > 1.0) {
            t = 1.0;
        }
    }
    const double dx = p[0] - (a[0] + t * sx);
    const double dy = p[1] - (a[1] + t * sy);
    const double dz = p[2] - (a[2] + t * sz);
    return dx * dx + dy * dy + dz * dz;
}

}  // namespace

py::dict build_preview_index(
    py::array_t<std::int32_t, py::array::c_style | py::array::forcecast> timeline_layers,
    py::array_t<std::int32_t, py::array::c_style | py::array::forcecast> segment_step_indices,
    int layer_min,
    int layer_max
) {
    auto timeline = timeline_layers.unchecked<1>();
    auto segment_steps = segment_step_indices.unchecked<1>();

    int layer_count = std::max(0, layer_max - layer_min + 1);
    std::vector<std::int32_t> counts(static_cast<std::size_t>(layer_count), 0);
    for (py::ssize_t index = 0; index < timeline.shape(0); ++index) {
        int layer = timeline(index);
        if (layer >= layer_min && layer <= layer_max) {
            counts[static_cast<std::size_t>(layer - layer_min)] += 1;
        }
    }

    py::array_t<std::int32_t> prefix({layer_count + 1});
    auto prefix_mut = prefix.mutable_unchecked<1>();
    prefix_mut(0) = 0;
    for (int index = 0; index < layer_count; ++index) {
        prefix_mut(index + 1) = prefix_mut(index) + counts[static_cast<std::size_t>(index)];
    }

    py::array_t<std::int32_t> timeline_indices({prefix_mut(layer_count)});
    auto timeline_indices_mut = timeline_indices.mutable_unchecked<1>();
    std::vector<std::int32_t> cursor(static_cast<std::size_t>(layer_count), 0);
    for (int index = 0; index < layer_count; ++index) {
        cursor[static_cast<std::size_t>(index)] = prefix_mut(index);
    }
    for (py::ssize_t index = 0; index < timeline.shape(0); ++index) {
        int layer = timeline(index);
        if (layer < layer_min || layer > layer_max) {
            continue;
        }
        int offset = layer - layer_min;
        std::int32_t write_at = cursor[static_cast<std::size_t>(offset)]++;
        timeline_indices_mut(write_at) = static_cast<std::int32_t>(index);
    }

    py::array_t<std::int32_t> segment_steps_out({segment_steps.shape(0)});
    py::array_t<std::int32_t> segment_indices({segment_steps.shape(0)});
    auto segment_steps_out_mut = segment_steps_out.mutable_unchecked<1>();
    auto segment_indices_mut = segment_indices.mutable_unchecked<1>();
    for (py::ssize_t index = 0; index < segment_steps.shape(0); ++index) {
        segment_steps_out_mut(index) = segment_steps(index);
        segment_indices_mut(index) = static_cast<std::int32_t>(index);
    }

    py::dict result;
    result["layer_prefix_counts"] = prefix;
    result["timeline_indices"] = timeline_indices;
    result["segment_step_indices"] = segment_steps_out;
    result["segment_indices"] = segment_indices;
    result["source"] = py::str("native");
    return result;
}

std::pair<py::array_t<double>, py::array_t<double>> profile_to_segments_distance_batch(
    py::array_t<double, py::array::c_style | py::array::forcecast> tip_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> axis_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> profile_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> starts_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> ends_arr
) {
    const double* tip = tip_arr.data();
    const double* axis = axis_arr.data();
    const py::ssize_t n = starts_arr.shape(0);
    auto segs = compile_profile(profile_arr.data(), profile_arr.shape(0));
    const double* starts = starts_arr.data();
    const double* ends = ends_arr.data();

    py::array_t<double> out_d({n});
    py::array_t<double> out_h({n});
    double* d_ptr = out_d.mutable_data();
    double* h_ptr = out_h.mutable_data();

    {
        py::gil_scoped_release release;
#ifdef _OPENMP
        if (n >= 512) {
#pragma omp parallel for schedule(static)
            for (std::int64_t i = 0; i < static_cast<std::int64_t>(n); ++i) {
                auto res = profile_segment_distance_exact(
                    tip, axis, segs, starts + 3 * i, ends + 3 * i
                );
                d_ptr[i] = res.first;
                h_ptr[i] = res.second;
            }
        } else {
            for (py::ssize_t i = 0; i < n; ++i) {
                auto res = profile_segment_distance_exact(
                    tip, axis, segs, starts + 3 * i, ends + 3 * i
                );
                d_ptr[i] = res.first;
                h_ptr[i] = res.second;
            }
        }
#else
        for (py::ssize_t i = 0; i < n; ++i) {
            auto res = profile_segment_distance_exact(
                tip, axis, segs, starts + 3 * i, ends + 3 * i
            );
            d_ptr[i] = res.first;
            h_ptr[i] = res.second;
        }
#endif
    }
    return {out_d, out_h};
}

py::tuple solve_xyzac_rotary_batch(
    py::array_t<double, py::array::c_style | py::array::forcecast> nax_arr,
    double a_off,
    double a_lo,
    double a_hi,
    double c_off,
    double c_lo,
    double c_hi,
    double c_eq_lo,
    double c_eq_hi,
    bool has_pref,
    py::array_t<double, py::array::c_style | py::array::forcecast> pref_a_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> pref_c_arr
) {
    const py::ssize_t n = nax_arr.shape(0);
    const double* nax = nax_arr.data();
    const double* pref_a = has_pref ? pref_a_arr.data() : nullptr;
    const double* pref_c = has_pref ? pref_c_arr.data() : nullptr;

    py::array_t<double> out_a({n});
    py::array_t<double> out_c({n});
    py::array_t<std::uint8_t> out_sing({n});
    double* a_ptr = out_a.mutable_data();
    double* c_ptr = out_c.mutable_data();
    std::uint8_t* sing_ptr = out_sing.mutable_data();

    int status = 0;
    py::ssize_t err_idx = -1;

    {
        py::gil_scoped_release release;
        double prev_a = 0.0;
        double prev_c = 0.0;
        bool has_prev = false;

        for (py::ssize_t i = 0; i < n; ++i) {
            const double qx = nax[3 * i];
            const double qy = nax[3 * i + 1];
            const double qz = nax[3 * i + 2];
            const double radial = std::hypot(qx, qy);
            if (radial <= 1.0e-8) {
                sing_ptr[i] = 1;
                if (qz > 0.0) {
                    status = 1;
                    err_idx = i;
                    break;
                }
                const double cv = has_pref ? pref_c[i] : (has_prev ? prev_c : 0.0);
                const double eff_c = cv + c_off;
                if (!std::isfinite(eff_c) || eff_c < c_lo || eff_c > c_hi) {
                    status = 2;
                    err_idx = i;
                    break;
                }
                a_ptr[i] = 0.0;
                c_ptr[i] = cv;
                prev_a = 0.0;
                prev_c = cv;
                has_prev = true;
                continue;
            }
            sing_ptr[i] = 0;
            const double seed_a = has_pref ? pref_a[i] : (has_prev ? prev_a : 0.0);
            const double seed_c = has_pref ? pref_c[i] : (has_prev ? prev_c : 0.0);
            const double clamped = std::max(-1.0, std::min(1.0, -qz));
            const double ang = std::acos(clamped);
            const double branches[2][2] = {
                {ang, std::atan2(-qx, -qy)},
                {-ang, std::atan2(qx, qy)},
            };
            double best_cost = kInf;
            double best_a = 0.0;
            double best_c = 0.0;
            bool found = false;
            for (int b = 0; b < 2; ++b) {
                const double a_cand = branches[b][0];
                const double base_c = branches[b][1];
                const double eff_a = a_cand + a_off;
                if (eff_a < a_lo || eff_a > a_hi) {
                    continue;
                }
                const double da = std::abs(a_cand - seed_a);
                const std::int64_t k_min =
                    static_cast<std::int64_t>(std::floor((c_eq_lo - base_c) / kTwoPi)) - 1;
                const std::int64_t k_max =
                    static_cast<std::int64_t>(std::ceil((c_eq_hi - base_c) / kTwoPi)) + 1;
                const std::int64_t k_near =
                    static_cast<std::int64_t>(std::llround((seed_c - base_c) / kTwoPi));
                bool local_found = false;
                auto try_k = [&](std::int64_t k) {
                    const double cv = base_c + static_cast<double>(k) * kTwoPi;
                    const double eff_c = cv + c_off;
                    if (c_lo <= eff_c && eff_c <= c_hi) {
                        const double cost = da + std::abs(cv - seed_c);
                        if (cost < best_cost) {
                            best_cost = cost;
                            best_a = a_cand;
                            best_c = cv;
                            found = true;
                        }
                        local_found = true;
                    }
                };
                if (k_min <= k_near && k_near <= k_max) {
                    const std::int64_t ks[3] = {k_near, k_near - 1, k_near + 1};
                    for (std::int64_t k : ks) {
                        if (k >= k_min && k <= k_max) {
                            try_k(k);
                        }
                    }
                } else {
                    try_k(k_min);
                    try_k(k_max);
                }
                if (!local_found) {
                    for (std::int64_t k = k_min; k <= k_max; ++k) {
                        try_k(k);
                    }
                }
            }
            if (!found) {
                status = 1;
                err_idx = i;
                break;
            }
            a_ptr[i] = best_a;
            c_ptr[i] = best_c;
            prev_a = best_a;
            prev_c = best_c;
            has_prev = true;
        }
    }
    return py::make_tuple(out_a, out_c, out_sing, status, err_idx);
}

py::tuple check_ipw_and_obstacle_collisions(
    py::array_t<double, py::array::c_style | py::array::forcecast> tp_pos_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> tp_axis_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> mot_pos_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> mot_axis_arr,
    py::array_t<std::uint8_t, py::array::c_style | py::array::forcecast> is_dep_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> bead_rad_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> profile_arr,
    py::array_t<double, py::array::c_style | py::array::forcecast> obs_bounds_arr,
    py::array_t<std::uint8_t, py::array::c_style | py::array::forcecast> obs_is_sub_arr,
    double sample_error,
    bool check_ipw,
    bool stop_on_collision,
    py::object checkpoint
) {
    const py::ssize_t n_pts = tp_pos_arr.shape(0);
    const py::ssize_t n_prof = profile_arr.shape(0);
    const py::ssize_t n_obs = obs_bounds_arr.shape(0);
    const double* tp_pos = tp_pos_arr.data();
    const double* tp_axis = tp_axis_arr.data();
    const double* mot_pos = mot_pos_arr.data();
    const double* mot_axis = mot_axis_arr.data();
    const std::uint8_t* is_dep = is_dep_arr.data();
    const double* bead_rad = bead_rad_arr.data();
    const double* prof = profile_arr.data();
    const double* obs_b = obs_bounds_arr.data();
    const std::uint8_t* obs_sub = obs_is_sub_arr.data();
    const bool has_checkpoint = !checkpoint.is_none();

    auto frustum_segs = compile_profile(prof, n_prof);
    bool behind_tip = true;
    double reach = 0.0;
    for (py::ssize_t p = 0; p < n_prof; ++p) {
        const double r = prof[2 * p];
        const double z = prof[2 * p + 1];
        if (z < 0.0) {
            behind_tip = false;
        }
        const double hr = std::hypot(r, z);
        if (hr > reach) {
            reach = hr;
        }
    }

    struct DepSeg {
        double s[3];
        double e[3];
        double sh_s[3];
        double sh_e[3];
        double bmin[3];
        double bmax[3];
        double rad;
        int source_pt_idx;
    };
    struct CellEntry {
        std::vector<int> ids;
        double cmin[3] = {kInf, kInf, kInf};
        double cmax[3] = {-kInf, -kInf, -kInf};
    };

    std::vector<DepSeg> deposited;
    deposited.reserve(static_cast<std::size_t>(n_pts));
    std::unordered_map<std::int64_t, CellEntry> grid;
    grid.reserve(4096);
    std::vector<int> large_segs;
    int indexed_count = 0;
    constexpr double kCellSize = 4.0;
    constexpr double kInvCell = 1.0 / kCellSize;

    double max_dep_r_xy = 0.0;
    double max_dep_z = -kInf;
    double dep_min[3] = {kInf, kInf, kInf};
    double dep_max[3] = {-kInf, -kInf, -kInf};

    std::vector<std::tuple<int, int, int, int>> hits;
    std::int64_t checked = 0;
    std::vector<int> nearby_obs;
    nearby_obs.reserve(static_cast<std::size_t>(n_obs));
    std::vector<int> cand_buf;
    cand_buf.reserve(128);
    std::vector<int> seen_stamp;
    int cur_stamp = 0;

    auto add_to_grid = [&](int dep_i) {
        const DepSeg& d = deposited[static_cast<std::size_t>(dep_i)];
        const double cbx0 = std::min(d.sh_s[0], d.sh_e[0]);
        const double cby0 = std::min(d.sh_s[1], d.sh_e[1]);
        const double cbz0 = std::min(d.sh_s[2], d.sh_e[2]);
        const double cbx1 = std::max(d.sh_s[0], d.sh_e[0]);
        const double cby1 = std::max(d.sh_s[1], d.sh_e[1]);
        const double cbz1 = std::max(d.sh_s[2], d.sh_e[2]);
        const int x0 = static_cast<int>(std::floor((d.bmin[0] - 1.0e-9) * kInvCell));
        const int x1 = static_cast<int>(std::floor((d.bmax[0] + 1.0e-9) * kInvCell));
        const int y0 = static_cast<int>(std::floor((d.bmin[1] - 1.0e-9) * kInvCell));
        const int y1 = static_cast<int>(std::floor((d.bmax[1] + 1.0e-9) * kInvCell));
        const int z0 = static_cast<int>(std::floor((d.bmin[2] - 1.0e-9) * kInvCell));
        const int z1 = static_cast<int>(std::floor((d.bmax[2] + 1.0e-9) * kInvCell));
        if (static_cast<std::int64_t>(x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1) > 1024) {
            large_segs.push_back(dep_i);
            return;
        }
        for (int ix = x0; ix <= x1; ++ix) {
            for (int iy = y0; iy <= y1; ++iy) {
                for (int iz = z0; iz <= z1; ++iz) {
                    CellEntry& cell = grid[pack_cell(ix, iy, iz)];
                    cell.ids.push_back(dep_i);
                    if (cbx0 < cell.cmin[0]) cell.cmin[0] = cbx0;
                    if (cby0 < cell.cmin[1]) cell.cmin[1] = cby0;
                    if (cbz0 < cell.cmin[2]) cell.cmin[2] = cbz0;
                    if (cbx1 > cell.cmax[0]) cell.cmax[0] = cbx1;
                    if (cby1 > cell.cmax[1]) cell.cmax[1] = cby1;
                    if (cbz1 > cell.cmax[2]) cell.cmax[2] = cbz1;
                }
            }
        }
    };

    auto record_dep = [&](int seg_idx) {
        const int right_idx = seg_idx + 1;
        if (!is_dep[right_idx]) {
            return;
        }
        DepSeg d{};
        const double* lp = tp_pos + 3 * seg_idx;
        const double* rp = tp_pos + 3 * right_idx;
        const double* la = tp_axis + 3 * seg_idx;
        const double* ra = tp_axis + 3 * right_idx;
        const double rad = bead_rad[right_idx];
        d.rad = rad;
        d.source_pt_idx = right_idx;
        for (int k = 0; k < 3; ++k) {
            d.s[k] = lp[k];
            d.e[k] = rp[k];
            d.sh_s[k] = lp[k] + la[k] * rad;
            d.sh_e[k] = rp[k] + ra[k] * rad;
            d.bmin[k] = std::min(lp[k], rp[k]) - rad;
            d.bmax[k] = std::max(lp[k], rp[k]) + rad;
            const double mn = std::min({d.sh_s[k], d.sh_e[k], lp[k], rp[k]}) - rad;
            const double mx = std::max({d.sh_s[k], d.sh_e[k], lp[k], rp[k]}) + rad;
            if (mn < dep_min[k]) dep_min[k] = mn;
            if (mx > dep_max[k]) dep_max[k] = mx;
        }
        const double rxy =
            std::max(std::hypot(d.sh_s[0], d.sh_s[1]), std::hypot(d.sh_e[0], d.sh_e[1])) + rad;
        if (rxy > max_dep_r_xy) {
            max_dep_r_xy = rxy;
        }
        const double mz = std::max(d.sh_s[2], d.sh_e[2]) + rad;
        if (mz > max_dep_z) {
            max_dep_z = mz;
        }
        deposited.push_back(d);
    };

    auto aabb_below_tip = [&](const double pos[3], const double up[3]) -> bool {
        if (max_dep_z == -kInf) {
            return true;
        }
        const double max_proj = (up[0] >= 0.0 ? dep_max[0] : dep_min[0]) * up[0]
                              + (up[1] >= 0.0 ? dep_max[1] : dep_min[1]) * up[1]
                              + (up[2] >= 0.0 ? dep_max[2] : dep_min[2]) * up[2];
        const double tip_proj = pos[0] * up[0] + pos[1] * up[1] + pos[2] * up[2];
        return max_proj <= tip_proj + 1.0e-6;
    };

    {
        py::gil_scoped_release release;
        for (py::ssize_t seg_idx = 0; seg_idx + 1 < n_pts; ++seg_idx) {
            if (has_checkpoint && (seg_idx & 2047) == 0) {
                py::gil_scoped_acquire acquire;
                checkpoint();
            }
            const int right_idx = static_cast<int>(seg_idx + 1);
            const double* lp = mot_pos + 3 * seg_idx;
            const double* rp = mot_pos + 3 * right_idx;
            const double* la = mot_axis + 3 * seg_idx;
            const double* ra = mot_axis + 3 * right_idx;

            double dot = la[0] * ra[0] + la[1] * ra[1] + la[2] * ra[2];
            if (dot > 1.0) {
                dot = 1.0;
            } else if (dot < -1.0) {
                dot = -1.0;
            }
            const double angle = (dot >= 1.0 - 1.0e-12) ? 0.0 : std::acos(dot);
            const double dx = rp[0] - lp[0];
            const double dy = rp[1] - lp[1];
            const double dz = rp[2] - lp[2];
            const double dist = std::sqrt(dx * dx + dy * dy + dz * dz);
            const double motion_bound = (angle == 0.0) ? dist : (dist + angle * reach);
            const int count = std::max(1, static_cast<int>(std::ceil(motion_bound / sample_error)));

            if (check_ipw && behind_tip && angle == 0.0) {
                const double ux = -la[0], uy = -la[1], uz = -la[2];
                const double up_v[3] = {ux, uy, uz};
                bool seg_ipw_skip = false;
                if (max_dep_z == -kInf) {
                    seg_ipw_skip = true;
                } else if (
                    std::abs(ux) <= 1.0e-6 && std::abs(uy) <= 1.0e-6 && uz >= 1.0 - 1.0e-6
                ) {
                    if (std::min(lp[2], rp[2]) >= max_dep_z - 1.0e-6) {
                        seg_ipw_skip = true;
                    }
                } else if (std::abs(uz) <= 1.0e-6) {
                    const double p0 = lp[0] * ux + lp[1] * uy;
                    const double p1 = rp[0] * ux + rp[1] * uy;
                    if (std::min(p0, p1) >= max_dep_r_xy - 1.0e-6) {
                        seg_ipw_skip = true;
                    }
                } else if (aabb_below_tip(lp, up_v) && aabb_below_tip(rp, up_v)) {
                    seg_ipw_skip = true;
                }
                if (seg_ipw_skip) {
                    bool any_obs_near = false;
                    for (py::ssize_t oi = 0; oi < n_obs; ++oi) {
                        const double* ob = obs_b + 6 * oi;
                        auto ahead = [&](const double p[3]) {
                            const double mp = la[0] * ((la[0] >= 0.0 ? ob[0] : ob[3]) - p[0])
                                            + la[1] * ((la[1] >= 0.0 ? ob[1] : ob[4]) - p[1])
                                            + la[2] * ((la[2] >= 0.0 ? ob[2] : ob[5]) - p[2]);
                            return mp > 1.0e-9;
                        };
                        if (!ahead(lp) || !ahead(rp)) {
                            any_obs_near = true;
                            break;
                        }
                    }
                    if (!any_obs_near) {
                        checked += (count + 1);
                        record_dep(static_cast<int>(seg_idx));
                        continue;
                    }
                }
            }

            const double inv_c = 1.0 / static_cast<double>(count);
            for (int m = 0; m <= count; ++m) {
                ++checked;
                const double f = static_cast<double>(m) * inv_c;
                const double pos[3] = {lp[0] + dx * f, lp[1] + dy * f, lp[2] + dz * f};
                double ax[3] = {la[0], la[1], la[2]};
                if (angle != 0.0) {
                    const double g = 1.0 - f;
                    ax[0] = la[0] * g + ra[0] * f;
                    ax[1] = la[1] * g + ra[1] * f;
                    ax[2] = la[2] * g + ra[2] * f;
                    const double alen = std::sqrt(ax[0] * ax[0] + ax[1] * ax[1] + ax[2] * ax[2]);
                    if (alen > 0.0) {
                        ax[0] /= alen;
                        ax[1] /= alen;
                        ax[2] /= alen;
                    } else {
                        ax[0] = la[0];
                        ax[1] = la[1];
                        ax[2] = la[2];
                    }
                }
                const double up[3] = {-ax[0], -ax[1], -ax[2]};

                nearby_obs.clear();
                for (py::ssize_t oi = 0; oi < n_obs; ++oi) {
                    const double* ob = obs_b + 6 * oi;
                    if (behind_tip) {
                        const double mp = ax[0] * ((ax[0] >= 0.0 ? ob[0] : ob[3]) - pos[0])
                                        + ax[1] * ((ax[1] >= 0.0 ? ob[1] : ob[4]) - pos[1])
                                        + ax[2] * ((ax[2] >= 0.0 ? ob[2] : ob[5]) - pos[2]);
                        if (mp > 1.0e-9) {
                            continue;
                        }
                    }
                    nearby_obs.push_back(static_cast<int>(oi));
                }

                bool ipw_skip = false;
                if (check_ipw && behind_tip) {
                    if (max_dep_z == -kInf) {
                        ipw_skip = true;
                    } else if (
                        std::abs(up[0]) <= 1.0e-6
                        && std::abs(up[1]) <= 1.0e-6
                        && up[2] >= 1.0 - 1.0e-6
                    ) {
                        if (pos[2] >= max_dep_z - 1.0e-6) {
                            ipw_skip = true;
                        }
                    } else if (
                        std::abs(up[2]) <= 1.0e-6
                        && pos[0] * up[0] + pos[1] * up[1] >= max_dep_r_xy - 1.0e-6
                    ) {
                        ipw_skip = true;
                    } else if (aabb_below_tip(pos, up)) {
                        ipw_skip = true;
                    }
                }
                if (ipw_skip && nearby_obs.empty()) {
                    continue;
                }

                if (check_ipw && !ipw_skip && indexed_count < static_cast<int>(deposited.size())) {
                    for (int di = indexed_count; di < static_cast<int>(deposited.size()); ++di) {
                        add_to_grid(di);
                    }
                    indexed_count = static_cast<int>(deposited.size());
                }

                const int before = static_cast<int>(deposited.size()) - 2;
                const double tip_proj = pos[0] * up[0] + pos[1] * up[1] + pos[2] * up[2] + 1.0e-6;

                for (py::ssize_t pi = 0; pi < n_prof; ++pi) {
                    const double rad = prof[2 * pi];
                    const double zv = prof[2 * pi + 1];
                    const double ctr[3] = {
                        pos[0] - ax[0] * zv,
                        pos[1] - ax[1] * zv,
                        pos[2] - ax[2] * zv,
                    };
                    for (int oi : nearby_obs) {
                        if (obs_sub[oi] && pi == 0
                            && (is_dep[right_idx] || (m == 0 && is_dep[seg_idx]))) {
                            continue;
                        }
                        const double* ob = obs_b + 6 * oi;
                        double d2 = 0.0;
                        for (int k = 0; k < 3; ++k) {
                            const double near_v = std::min(ob[3 + k], std::max(ob[k], ctr[k]));
                            const double diff = ctr[k] - near_v;
                            d2 += diff * diff;
                        }
                        if (d2 <= rad * rad) {
                            hits.emplace_back(0, right_idx, oi, static_cast<int>(seg_idx));
                        }
                    }

                    if (check_ipw && !ipw_skip && pi > 0 && before > 0) {
                        const double span_r = rad + 1.0;
                        const int x0 = static_cast<int>(std::floor((ctr[0] - span_r) * kInvCell));
                        const int x1 = static_cast<int>(std::floor((ctr[0] + span_r) * kInvCell));
                        const int y0 = static_cast<int>(std::floor((ctr[1] - span_r) * kInvCell));
                        const int y1 = static_cast<int>(std::floor((ctr[1] + span_r) * kInvCell));
                        const int z0 = static_cast<int>(std::floor((ctr[2] - span_r) * kInvCell));
                        const int z1 = static_cast<int>(std::floor((ctr[2] + span_r) * kInvCell));

                        if (seen_stamp.size() < deposited.size()) {
                            seen_stamp.resize(deposited.size(), 0);
                        }
                        ++cur_stamp;
                        cand_buf.clear();

                        for (int ix = x0; ix <= x1; ++ix) {
                            for (int iy = y0; iy <= y1; ++iy) {
                                for (int iz = z0; iz <= z1; ++iz) {
                                    auto it = grid.find(pack_cell(ix, iy, iz));
                                    if (it == grid.end()) {
                                        continue;
                                    }
                                    const CellEntry& cell = it->second;
                                    if (behind_tip) {
                                        const double mxp =
                                            (up[0] >= 0.0 ? cell.cmax[0] : cell.cmin[0]) * up[0]
                                            + (up[1] >= 0.0 ? cell.cmax[1] : cell.cmin[1]) * up[1]
                                            + (up[2] >= 0.0 ? cell.cmax[2] : cell.cmin[2]) * up[2];
                                        if (mxp <= tip_proj) {
                                            continue;
                                        }
                                    }
                                    for (int id : cell.ids) {
                                        if (id >= before) {
                                            break;
                                        }
                                        if (seen_stamp[static_cast<std::size_t>(id)] != cur_stamp) {
                                            seen_stamp[static_cast<std::size_t>(id)] = cur_stamp;
                                            cand_buf.push_back(id);
                                        }
                                    }
                                }
                            }
                        }
                        for (int id : large_segs) {
                            if (id >= before) {
                                break;
                            }
                            if (seen_stamp[static_cast<std::size_t>(id)] != cur_stamp) {
                                seen_stamp[static_cast<std::size_t>(id)] = cur_stamp;
                                cand_buf.push_back(id);
                            }
                        }
                        if (!cand_buf.empty()) {
                            std::sort(cand_buf.begin(), cand_buf.end());
                            for (int id : cand_buf) {
                                const DepSeg& d = deposited[static_cast<std::size_t>(id)];
                                if (n_prof >= 2) {
                                    const double p0 =
                                        d.sh_s[0] * up[0] + d.sh_s[1] * up[1] + d.sh_s[2] * up[2];
                                    const double p1 =
                                        d.sh_e[0] * up[0] + d.sh_e[1] * up[1] + d.sh_e[2] * up[2];
                                    if (p0 <= tip_proj && p1 <= tip_proj) {
                                        continue;
                                    }
                                }
                                const double pad = d.rad + rad;
                                if (ctr[0] < d.bmin[0] - rad || ctr[0] > d.bmax[0] + rad
                                    || ctr[1] < d.bmin[1] - rad || ctr[1] > d.bmax[1] + rad
                                    || ctr[2] < d.bmin[2] - rad || ctr[2] > d.bmax[2] + rad) {
                                    continue;
                                }
                                const double d2 = point_segment_distance_sq(ctr, d.s, d.e);
                                if (d2 <= pad * pad) {
                                    if (n_prof >= 2) {
                                        auto fr = profile_segment_distance_exact(
                                            pos, up, frustum_segs, d.sh_s, d.sh_e
                                        );
                                        if (fr.second <= 1.0e-6 || fr.first > d.rad) {
                                            continue;
                                        }
                                    }
                                    hits.emplace_back(
                                        1, right_idx, d.source_pt_idx, static_cast<int>(seg_idx)
                                    );
                                    break;
                                }
                            }
                        }
                    }
                }
            }
            if (stop_on_collision && !hits.empty()) {
                return py::make_tuple(checked, hits);
            }
            record_dep(static_cast<int>(seg_idx));
        }
    }
    return py::make_tuple(checked, hits);
}

py::dict build_prusaslicer_path_buffers(
    py::array_t<float, py::array::c_style | py::array::forcecast> starts_arr,
    py::array_t<float, py::array::c_style | py::array::forcecast> ends_arr,
    py::array_t<std::int32_t, py::array::c_style | py::array::forcecast> layers_arr,
    py::array_t<std::int32_t, py::array::c_style | py::array::forcecast> steps_arr,
    py::array_t<std::uint8_t, py::array::c_style | py::array::forcecast> move_codes_arr,
    py::array_t<std::uint8_t, py::array::c_style | py::array::forcecast> role_codes_arr,
    py::array_t<float, py::array::c_style | py::array::forcecast> feedrates_arr,
    py::array_t<float, py::array::c_style | py::array::forcecast> delta_es_arr,
    py::array_t<float, py::array::c_style | py::array::forcecast> widths_arr,
    py::array_t<float, py::array::c_style | py::array::forcecast> heights_arr,
    py::array_t<float, py::array::c_style | py::array::forcecast> axes_arr,
    py::array_t<std::uint8_t, py::array::c_style | py::array::forcecast> spatial_arr,
    int requested_sides,
    double filament_diameter_mm,
    double filament_density_g_cm3
) {
    static constexpr int kNumRoles = 14;
    static constexpr int kVertStride = 13;  // pos(3) + norm(3) + role,spd,w,h(4) + flow,layer,step(3)
    static constexpr int kLineExtraStride = 6;  // pos(3) + layer,step,kind(3)
    const py::ssize_t n = starts_arr.shape(0);

    const float* starts = starts_arr.data();
    const float* ends = ends_arr.data();
    const std::int32_t* layers = layers_arr.data();
    const std::int32_t* steps = steps_arr.data();
    const std::uint8_t* moves = move_codes_arr.data();
    const std::uint8_t* roles = role_codes_arr.data();
    const float* feeds = feedrates_arr.data();
    const float* delta_es = delta_es_arr.data();
    const float* widths = widths_arr.data();
    const float* heights = heights_arr.data();
    const float* axes = axes_arr.data();
    const std::uint8_t* spatial = spatial_arr.data();

    const double fil_radius = std::max(0.1, filament_diameter_mm * 0.5);
    const double fil_area = 3.14159265358979323846 * fil_radius * fil_radius;
    const double g_per_mm_fil = fil_area * filament_density_g_cm3 * 1.0e-3;

    std::int64_t role_counts[kNumRoles] = {};
    double role_len[kNumRoles] = {};
    double role_time[kNumRoles] = {};
    double role_fil_mm[kNumRoles] = {};
    double role_fil_g[kNumRoles] = {};
    std::int64_t special_counts[5] = {};  // travel, retract, prime, wipe, seam
    double special_time[5] = {};

    std::vector<std::int32_t> extrude_slot(static_cast<std::size_t>(n), -1);
    std::vector<std::int32_t> travel_idx;
    std::vector<std::int32_t> wipe_idx;
    std::vector<std::int32_t> retract_idx;
    std::vector<std::int32_t> prime_idx;
    std::vector<std::int32_t> seam_idx;

    float min_spd = 1.0e30f, max_spd = -1.0e30f;
    float min_h = 1.0e30f, max_h = -1.0e30f;
    float min_w = 1.0e30f, max_w = -1.0e30f;
    float min_flow = 1.0e30f, max_flow = -1.0e30f;

    std::int64_t total_extrude = 0;
    {
        py::gil_scoped_release release;
        bool prev_was_extrude = false;
        std::int32_t prev_layer = std::numeric_limits<std::int32_t>::min();
        float prev_end[3] = {0.0f, 0.0f, 0.0f};
        for (py::ssize_t i = 0; i < n; ++i) {
            const std::uint8_t mv = moves[i];
            const bool has_len = spatial[i] != 0;
            const float dx = ends[3 * i] - starts[3 * i];
            const float dy = ends[3 * i + 1] - starts[3 * i + 1];
            const float dz = ends[3 * i + 2] - starts[3 * i + 2];
            const double seg_len = std::sqrt(
                static_cast<double>(dx) * dx + static_cast<double>(dy) * dy + static_cast<double>(dz) * dz
            );
            const float raw_feed = feeds[i];
            const double feed_mm_s = (std::isfinite(raw_feed) && raw_feed > 1.0f)
                ? (static_cast<double>(raw_feed) / 60.0)
                : (mv == 0 ? 80.0 : 30.0);
            const double dt = (seg_len > 1.0e-7) ? (seg_len / std::max(0.5, feed_mm_s)) : 0.0;

            if (mv == 5 && has_len && seg_len > 1.0e-7) {
                const int r = std::min(kNumRoles - 1, static_cast<int>(roles[i]));
                const float w = (std::isfinite(widths[i]) && widths[i] > 0.02f) ? widths[i] : 0.4f;
                const float h = (std::isfinite(heights[i]) && heights[i] > 0.01f) ? heights[i] : 0.2f;
                const float spd = static_cast<float>(feed_mm_s);
                const float de = std::isfinite(delta_es[i]) ? delta_es[i] : 0.0f;
                const double vol_mm3 = (de > 1.0e-7f)
                    ? (static_cast<double>(de) * fil_area)
                    : (static_cast<double>(w) * static_cast<double>(h) * seg_len);
                const double fil_mm = vol_mm3 / fil_area;
                const float flow = (dt > 1.0e-7) ? static_cast<float>(vol_mm3 / dt) : 0.0f;

                extrude_slot[static_cast<std::size_t>(i)] = static_cast<std::int32_t>(role_counts[r]);
                role_counts[r] += 1;
                role_len[r] += seg_len;
                role_time[r] += dt;
                role_fil_mm[r] += fil_mm;
                role_fil_g[r] += fil_mm * g_per_mm_fil;
                total_extrude += 1;

                if (spd < min_spd) min_spd = spd;
                if (spd > max_spd) max_spd = spd;
                if (h < min_h) min_h = h;
                if (h > max_h) max_h = h;
                if (w < min_w) min_w = w;
                if (w > max_w) max_w = w;
                if (flow < min_flow) min_flow = flow;
                if (flow > max_flow) max_flow = flow;

                const float gap2 = (starts[3 * i] - prev_end[0]) * (starts[3 * i] - prev_end[0])
                                 + (starts[3 * i + 1] - prev_end[1]) * (starts[3 * i + 1] - prev_end[1])
                                 + (starts[3 * i + 2] - prev_end[2]) * (starts[3 * i + 2] - prev_end[2]);
                if (!prev_was_extrude || layers[i] != prev_layer || gap2 > 0.04f) {
                    seam_idx.push_back(static_cast<std::int32_t>(i));
                    special_counts[4] += 1;
                }
                prev_was_extrude = true;
                prev_layer = layers[i];
                prev_end[0] = ends[3 * i];
                prev_end[1] = ends[3 * i + 1];
                prev_end[2] = ends[3 * i + 2];
            } else {
                prev_was_extrude = false;
                if (mv == 0 && has_len && seg_len > 1.0e-7) {
                    travel_idx.push_back(static_cast<std::int32_t>(i));
                    special_counts[0] += 1;
                    special_time[0] += dt;
                } else if (mv == 1) {
                    retract_idx.push_back(static_cast<std::int32_t>(i));
                    special_counts[1] += 1;
                    special_time[1] += 0.08;
                } else if (mv == 2) {
                    prime_idx.push_back(static_cast<std::int32_t>(i));
                    special_counts[2] += 1;
                    special_time[2] += 0.08;
                } else if (mv == 3 && has_len && seg_len > 1.0e-7) {
                    wipe_idx.push_back(static_cast<std::int32_t>(i));
                    special_counts[3] += 1;
                    special_time[3] += dt;
                }
            }
        }
    }

    struct VisSeg {
        float sx, sy, sz, ex, ey, ez;
        float ux, uy, uz;
        float spd, w, h, flow, layer_f, step_f;
        int role;
    };
    auto perp_dist_sq = [](float px, float py, float pz,
                           float ax, float ay, float az,
                           float bx, float by, float bz) -> float {
        const float abx = bx - ax, aby = by - ay, abz = bz - az;
        const float ab2 = abx * abx + aby * aby + abz * abz;
        if (ab2 < 1.0e-12f) return 0.0f;
        const float apx = px - ax, apy = py - ay, apz = pz - az;
        const float t = std::max(0.0f, std::min(1.0f, (apx * abx + apy * aby + apz * abz) / ab2));
        const float cx = ax + t * abx - px, cy = ay + t * aby - py, cz = az + t * abz - pz;
        return cx * cx + cy * cy + cz * cz;
    };

    std::vector<VisSeg> vis_segs;
    vis_segs.reserve(static_cast<std::size_t>(total_extrude));
    std::int64_t vis_role_counts[kNumRoles] = {};
    const bool do_merge = total_extrude > 80000;
    const bool heavy_merge = total_extrude > 400000;
    const float lod0_dot_thresh = heavy_merge ? 0.992f : 0.996f;
    const float lod0_chain_dot = heavy_merge ? 0.985f : 0.992f;
    const float lod0_axis_dot = heavy_merge ? 0.994f : 0.996f;
    const float lod0_mlen2_max = heavy_merge ? 36.0f : 25.0f;
    const float lod0_spd_thresh = heavy_merge ? 6.0f : 4.0f;
    const float lod0_chord_sq = heavy_merge ? (0.045f * 0.045f) : (0.025f * 0.025f);
    {
        py::gil_scoped_release release;
        bool has_prev = false;
        float prev_dir[3] = {0.0f, 0.0f, 0.0f};
        float chain_dir[3] = {0.0f, 0.0f, 0.0f};
        for (py::ssize_t i = 0; i < n; ++i) {
            if (extrude_slot[static_cast<std::size_t>(i)] < 0) {
                has_prev = false;
                continue;
            }
            const int r = std::min(kNumRoles - 1, static_cast<int>(roles[i]));
            const float sx = starts[3 * i], sy = starts[3 * i + 1], sz = starts[3 * i + 2];
            const float ex = ends[3 * i], ey = ends[3 * i + 1], ez = ends[3 * i + 2];
            const float dx = ex - sx, dy = ey - sy, dz = ez - sz;
            const float seg_len = std::sqrt(dx * dx + dy * dy + dz * dz);
            const float inv_len = 1.0f / std::max(1.0e-7f, seg_len);
            const float tx = dx * inv_len, ty = dy * inv_len, tz = dz * inv_len;
            const float ux = axes[3 * i], uy = axes[3 * i + 1], uz = axes[3 * i + 2];
            const float w = (std::isfinite(widths[i]) && widths[i] > 0.02f) ? widths[i] : 0.4f;
            const float h = (std::isfinite(heights[i]) && heights[i] > 0.01f) ? heights[i] : 0.2f;
            const float raw_feed = feeds[i];
            const float spd = (std::isfinite(raw_feed) && raw_feed > 1.0f) ? (raw_feed / 60.0f) : 30.0f;
            const float dt = seg_len / std::max(0.5f, spd);
            const float de = std::isfinite(delta_es[i]) ? delta_es[i] : 0.0f;
            const float vol_mm3 = (de > 1.0e-7f) ? static_cast<float>(de * fil_area) : (w * h * seg_len);
            const float flow = (dt > 1.0e-7f) ? (vol_mm3 / dt) : 0.0f;
            const float lf = static_cast<float>(layers[i]);
            const float sf = static_cast<float>(steps[i]);

            if (do_merge && has_prev) {
                VisSeg& back = vis_segs.back();
                const float gx = sx - back.ex, gy = sy - back.ey, gz = sz - back.ez;
                const float gap2 = gx * gx + gy * gy + gz * gz;
                const float dot_dir = tx * prev_dir[0] + ty * prev_dir[1] + tz * prev_dir[2];
                const float dot_chain = tx * chain_dir[0] + ty * chain_dir[1] + tz * chain_dir[2];
                const float axis_dot = ux * back.ux + uy * back.uy + uz * back.uz;
                const float mx = ex - back.sx, my = ey - back.sy, mz = ez - back.sz;
                const float mlen2 = mx * mx + my * my + mz * mz;
                if (back.role == r && back.layer_f == lf && gap2 < 4.0e-4f
                    && dot_dir > lod0_dot_thresh && dot_chain > lod0_chain_dot
                    && axis_dot > lod0_axis_dot
                    && std::abs(spd - back.spd) < lod0_spd_thresh && mlen2 < lod0_mlen2_max
                    && perp_dist_sq(back.ex, back.ey, back.ez, back.sx, back.sy, back.sz, ex, ey, ez) <= lod0_chord_sq) {
                    back.ex = ex;
                    back.ey = ey;
                    back.ez = ez;
                    back.step_f = sf;
                    prev_dir[0] = tx; prev_dir[1] = ty; prev_dir[2] = tz;
                    continue;
                }
            }
            vis_segs.push_back(VisSeg{
                sx, sy, sz, ex, ey, ez,
                ux, uy, uz,
                spd, w, h, flow, lf, sf, r,
            });
            vis_role_counts[r] += 1;
            prev_dir[0] = tx; prev_dir[1] = ty; prev_dir[2] = tz;
            chain_dir[0] = tx; chain_dir[1] = ty; chain_dir[2] = tz;
            has_prev = true;
        }
    }

    const std::int64_t vis_total = static_cast<std::int64_t>(vis_segs.size());
    int sides = requested_sides;
    if (sides < 4) sides = 4;
    if (sides > 8) sides = 8;
    if (vis_total > 220000 && sides > 4) {
        sides = 4;
    }

    auto compute_role_layout = [&](const std::vector<VisSeg>& segs,
                                   std::int64_t out_counts[14],
                                   std::int64_t out_offsets[14],
                                   std::vector<std::int64_t>& out_gseg) {
        for (int r = 0; r < kNumRoles; ++r) out_counts[r] = 0;
        for (const auto& s : segs) out_counts[s.role] += 1;
        std::int64_t cursor = 0;
        for (int r = 0; r < kNumRoles; ++r) {
            out_offsets[r] = cursor;
            cursor += out_counts[r];
        }
        out_gseg.resize(segs.size());
        std::int64_t role_cursor[14] = {};
        for (std::size_t i = 0; i < segs.size(); ++i) {
            const int r = segs[i].role;
            out_gseg[i] = out_offsets[r] + role_cursor[r]++;
        }
    };

    auto pack_solid_and_lines = [&](const std::vector<VisSeg>& segs,
                                    int tube_sides,
                                    bool emit_lines,
                                    py::array_t<float>& solid_verts,
                                    py::array_t<std::uint32_t>& solid_indices,
                                    py::array_t<std::int32_t>& solid_role_ranges,
                                    py::array_t<float>* line_verts_out,
                                    py::array_t<std::int32_t>* line_role_ranges_out) {
        const std::int64_t m = static_cast<std::int64_t>(segs.size());
        std::int64_t rc[14] = {};
        std::int64_t ro[14] = {};
        std::vector<std::int64_t> gseg_map;
        compute_role_layout(segs, rc, ro, gseg_map);

        const std::int64_t verts_per_seg = 2LL * tube_sides;
        const std::int64_t idx_per_seg = 6LL * tube_sides;
        solid_verts = py::array_t<float>({m * verts_per_seg, static_cast<std::int64_t>(kVertStride)});
        solid_indices = py::array_t<std::uint32_t>({m * idx_per_seg});
        solid_role_ranges = py::array_t<std::int32_t>({kNumRoles, 2});
        float* sv_ptr = solid_verts.mutable_data();
        std::uint32_t* si_ptr = solid_indices.mutable_data();
        std::int32_t* srr_ptr = solid_role_ranges.mutable_data();

        float* lv_ptr = nullptr;
        std::int32_t* lrr_ptr = nullptr;
        if (emit_lines && line_verts_out != nullptr && line_role_ranges_out != nullptr) {
            *line_verts_out = py::array_t<float>({m * 2LL, static_cast<std::int64_t>(kVertStride)});
            *line_role_ranges_out = py::array_t<std::int32_t>({kNumRoles, 2});
            lv_ptr = line_verts_out->mutable_data();
            lrr_ptr = line_role_ranges_out->mutable_data();
        }
        for (int r = 0; r < kNumRoles; ++r) {
            srr_ptr[2 * r] = static_cast<std::int32_t>(ro[r] * idx_per_seg);
            srr_ptr[2 * r + 1] = static_cast<std::int32_t>(rc[r] * idx_per_seg);
            if (lrr_ptr != nullptr) {
                lrr_ptr[2 * r] = static_cast<std::int32_t>(ro[r] * 2LL);
                lrr_ptr[2 * r + 1] = static_cast<std::int32_t>(rc[r] * 2LL);
            }
        }
        float cos_ring[8] = {};
        float sin_ring[8] = {};
        for (int k = 0; k < tube_sides; ++k) {
            const double ang = kTwoPi * static_cast<double>(k) / static_cast<double>(tube_sides);
            cos_ring[k] = static_cast<float>(std::cos(ang));
            sin_ring[k] = static_cast<float>(std::sin(ang));
        }
        py::gil_scoped_release release;
#ifdef _OPENMP
#pragma omp parallel for schedule(static) if (m >= 2048)
#endif
        for (std::int64_t i = 0; i < m; ++i) {
            const VisSeg& seg = segs[static_cast<std::size_t>(i)];
            const std::int64_t gseg = gseg_map[static_cast<std::size_t>(i)];
            const float sx = seg.sx, sy = seg.sy, sz = seg.sz;
            const float ex = seg.ex, ey = seg.ey, ez = seg.ez;
            const float dx = ex - sx, dy = ey - sy, dz = ez - sz;
            const float seg_len = std::sqrt(dx * dx + dy * dy + dz * dz);
            const float inv_len = 1.0f / std::max(1.0e-7f, seg_len);
            const float tx = dx * inv_len, ty = dy * inv_len, tz = dz * inv_len;

            float ux = seg.ux, uy = seg.uy, uz = seg.uz;
            const float ulen = std::sqrt(ux * ux + uy * uy + uz * uz);
            if (ulen > 1.0e-5f) {
                ux /= ulen; uy /= ulen; uz /= ulen;
            } else {
                ux = 0.0f; uy = 0.0f; uz = 1.0f;
            }
            float bx = ty * uz - tz * uy;
            float by = tz * ux - tx * uz;
            float bz = tx * uy - ty * ux;
            float blen = std::sqrt(bx * bx + by * by + bz * bz);
            if (blen < 1.0e-4f) {
                const float rx_ref = std::abs(tx) < 0.8f ? 1.0f : 0.0f;
                const float ry_ref = std::abs(tx) < 0.8f ? 0.0f : 1.0f;
                bx = -tz * ry_ref;
                by = tz * rx_ref;
                bz = tx * ry_ref - ty * rx_ref;
                blen = std::sqrt(bx * bx + by * by + bz * bz);
            }
            const float inv_b = 1.0f / std::max(1.0e-7f, blen);
            bx *= inv_b; by *= inv_b; bz *= inv_b;
            const float nx_up = by * tz - bz * ty;
            const float ny_up = bz * tx - bx * tz;
            const float nz_up = bx * ty - by * tx;

            const float w = seg.w;
            const float h = seg.h;
            const float rad_w = std::max(0.08f, w * 0.5f);
            const float rad_h = std::max(0.05f, h * 0.5f);
            const float inv_rw = 1.0f / rad_w;
            const float inv_rh = 1.0f / rad_h;
            const float spd = seg.spd;
            const float flow = seg.flow;
            const float role_f = static_cast<float>(seg.role);
            const float layer_f = seg.layer_f;
            const float step_f = seg.step_f;

            if (lv_ptr != nullptr) {
                float lnx = 0.58f * bx + 0.81f * nx_up;
                float lny = 0.58f * by + 0.81f * ny_up;
                float lnz = 0.58f * bz + 0.81f * nz_up;
                const float ln_inv = 1.0f / std::max(1.0e-7f, std::sqrt(lnx * lnx + lny * lny + lnz * lnz));
                lnx *= ln_inv; lny *= ln_inv; lnz *= ln_inv;
                float* l0 = lv_ptr + (gseg * 2LL) * kVertStride;
                l0[0] = sx; l0[1] = sy; l0[2] = sz;
                l0[3] = lnx; l0[4] = lny; l0[5] = lnz;
                l0[6] = role_f; l0[7] = spd; l0[8] = w; l0[9] = h;
                l0[10] = flow; l0[11] = layer_f; l0[12] = step_f;
                float* l1 = l0 + kVertStride;
                l1[0] = ex; l1[1] = ey; l1[2] = ez;
                l1[3] = lnx; l1[4] = lny; l1[5] = lnz;
                l1[6] = role_f; l1[7] = spd; l1[8] = w; l1[9] = h;
                l1[10] = flow; l1[11] = layer_f; l1[12] = step_f;
            }

            const std::uint32_t base_v = static_cast<std::uint32_t>(gseg * verts_per_seg);
            float* v_start = sv_ptr + (gseg * verts_per_seg) * kVertStride;
            float* v_end = v_start + static_cast<std::int64_t>(tube_sides) * kVertStride;
            for (int k = 0; k < tube_sides; ++k) {
                const float ck = cos_ring[k];
                const float sk = sin_ring[k];
                const float ox = bx * (rad_w * ck) + nx_up * (rad_h * sk);
                const float oy = by * (rad_w * ck) + ny_up * (rad_h * sk);
                const float oz = bz * (rad_w * ck) + nz_up * (rad_h * sk);
                float enx = bx * (ck * inv_rw) + nx_up * (sk * inv_rh);
                float eny = by * (ck * inv_rw) + ny_up * (sk * inv_rh);
                float enz = bz * (ck * inv_rw) + nz_up * (sk * inv_rh);
                const float en_inv = 1.0f / std::max(1.0e-7f, std::sqrt(enx * enx + eny * eny + enz * enz));
                enx *= en_inv; eny *= en_inv; enz *= en_inv;

                float* vs = v_start + static_cast<std::int64_t>(k) * kVertStride;
                vs[0] = sx + ox; vs[1] = sy + oy; vs[2] = sz + oz;
                vs[3] = enx; vs[4] = eny; vs[5] = enz;
                vs[6] = role_f; vs[7] = spd; vs[8] = w; vs[9] = h;
                vs[10] = flow; vs[11] = layer_f; vs[12] = step_f;

                float* ve = v_end + static_cast<std::int64_t>(k) * kVertStride;
                ve[0] = ex + ox; ve[1] = ey + oy; ve[2] = ez + oz;
                ve[3] = enx; ve[4] = eny; ve[5] = enz;
                ve[6] = role_f; ve[7] = spd; ve[8] = w; ve[9] = h;
                ve[10] = flow; ve[11] = layer_f; ve[12] = step_f;
            }
            std::uint32_t* idx_out = si_ptr + gseg * idx_per_seg;
            for (int k = 0; k < tube_sides; ++k) {
                const std::uint32_t kn = static_cast<std::uint32_t>((k + 1) % tube_sides);
                const std::uint32_t a = base_v + static_cast<std::uint32_t>(k);
                const std::uint32_t b = base_v + kn;
                const std::uint32_t c = base_v + static_cast<std::uint32_t>(tube_sides + k);
                const std::uint32_t d = base_v + static_cast<std::uint32_t>(tube_sides) + kn;
                idx_out[6 * k + 0] = a;
                idx_out[6 * k + 1] = c;
                idx_out[6 * k + 2] = b;
                idx_out[6 * k + 3] = b;
                idx_out[6 * k + 4] = c;
                idx_out[6 * k + 5] = d;
            }
        }
    };

    py::array_t<float> solid_verts;
    py::array_t<std::uint32_t> solid_indices;
    py::array_t<std::int32_t> solid_role_ranges;
    py::array_t<float> line_verts;
    py::array_t<std::int32_t> line_role_ranges;
    pack_solid_and_lines(
        vis_segs, sides, true,
        solid_verts, solid_indices, solid_role_ranges,
        &line_verts, &line_role_ranges
    );

    // LOD1: Continuous 4-sided 3D lit solid beads for silky 60 FPS orbit/zoom (zero scatter dots).
    py::array_t<float> orbit_solid_verts(std::vector<py::ssize_t>{0, kVertStride});
    py::array_t<std::uint32_t> orbit_solid_indices(std::vector<py::ssize_t>{0});
    py::array_t<std::int32_t> orbit_solid_role_ranges(std::vector<py::ssize_t>{kNumRoles, 2});
    std::memset(orbit_solid_role_ranges.mutable_data(), 0, sizeof(std::int32_t) * kNumRoles * 2);

    constexpr std::int64_t kOrbitMaxSegs = 110000;
    if (vis_total > 120000) {
        std::vector<VisSeg> orbit_segs;
        {
            py::gil_scoped_release release;
            orbit_segs.reserve(std::min<std::size_t>(vis_segs.size(), 260000));
            bool has_prev = false;
            float prev_dir[3] = {0.0f, 0.0f, 0.0f};
            float chain_dir[3] = {0.0f, 0.0f, 0.0f};
            for (const auto& s : vis_segs) {
                const float dx = s.ex - s.sx, dy = s.ey - s.sy, dz = s.ez - s.sz;
                const float seg_len = std::sqrt(dx * dx + dy * dy + dz * dz);
                const float inv_len = 1.0f / std::max(1.0e-7f, seg_len);
                const float tx = dx * inv_len, ty = dy * inv_len, tz = dz * inv_len;
                if (has_prev) {
                    VisSeg& back = orbit_segs.back();
                    const float gx = s.sx - back.ex, gy = s.sy - back.ey, gz = s.sz - back.ez;
                    const float gap2 = gx * gx + gy * gy + gz * gz;
                    const float dot_dir = tx * prev_dir[0] + ty * prev_dir[1] + tz * prev_dir[2];
                    const float dot_chain = tx * chain_dir[0] + ty * chain_dir[1] + tz * chain_dir[2];
                    const float mx = s.ex - back.sx, my = s.ey - back.sy, mz = s.ez - back.sz;
                    const float mlen2 = mx * mx + my * my + mz * mz;
                    if (back.role == s.role && back.layer_f == s.layer_f && gap2 < 0.04f
                        && dot_dir > 0.93f && dot_chain > 0.88f && mlen2 < 196.0f
                        && perp_dist_sq(back.ex, back.ey, back.ez, back.sx, back.sy, back.sz, s.ex, s.ey, s.ez) <= (0.16f * 0.16f)) {
                        back.ex = s.ex; back.ey = s.ey; back.ez = s.ez;
                        back.step_f = s.step_f;
                        prev_dir[0] = tx; prev_dir[1] = ty; prev_dir[2] = tz;
                        continue;
                    }
                }
                orbit_segs.push_back(s);
                prev_dir[0] = tx; prev_dir[1] = ty; prev_dir[2] = tz;
                chain_dir[0] = tx; chain_dir[1] = ty; chain_dir[2] = tz;
                has_prev = true;
            }

            if (static_cast<std::int64_t>(orbit_segs.size()) > kOrbitMaxSegs) {
                int layer_min_i = std::numeric_limits<int>::max();
                int layer_max_i = std::numeric_limits<int>::min();
                for (const auto& s : orbit_segs) {
                    const int li = static_cast<int>(std::lround(s.layer_f));
                    if (li < layer_min_i) layer_min_i = li;
                    if (li > layer_max_i) layer_max_i = li;
                }
                const int layer_span = std::max(1, layer_max_i - layer_min_i + 1);
                if (layer_span >= 4) {
                    const int layer_stride = std::max(
                        2,
                        static_cast<int>(std::ceil(static_cast<double>(orbit_segs.size()) / static_cast<double>(kOrbitMaxSegs)))
                    );
                    const int shell_stride = std::max(1, (layer_stride + 1) / 2);
                    std::vector<VisSeg> kept;
                    kept.reserve(static_cast<std::size_t>(kOrbitMaxSegs));
                    for (const auto& s : orbit_segs) {
                        const int li = static_cast<int>(std::lround(s.layer_f));
                        const bool is_shell = (s.role == 0 || s.role == 2 || s.role == 5 || s.role == 8);
                        const int stride = is_shell ? shell_stride : layer_stride;
                        if (li == layer_min_i || li == layer_max_i || ((li - layer_min_i) % stride) == 0) {
                            VisSeg ks = s;
                            if (stride > 1) {
                                ks.h = s.h * std::min(1.85f, std::max(1.0f, 0.60f * static_cast<float>(stride)));
                            }
                            kept.push_back(ks);
                        }
                    }
                    if (!kept.empty()) {
                        orbit_segs.swap(kept);
                    }
                }
            }

            // Connected polyline decimation if still over budget (keeps every loop continuous!).
            for (int pass = 0; pass < 4 && static_cast<std::int64_t>(orbit_segs.size()) > kOrbitMaxSegs; ++pass) {
                std::vector<VisSeg> dec;
                dec.reserve(orbit_segs.size() / 2 + 16);
                for (std::size_t i = 0; i < orbit_segs.size(); ++i) {
                    VisSeg cur = orbit_segs[i];
                    if (i + 1 < orbit_segs.size()) {
                        const VisSeg& nxt = orbit_segs[i + 1];
                        const float gx = nxt.sx - cur.ex, gy = nxt.sy - cur.ey, gz = nxt.sz - cur.ez;
                        const float gap2 = gx * gx + gy * gy + gz * gz;
                        if (cur.role == nxt.role && cur.layer_f == nxt.layer_f && gap2 < 0.25f) {
                            cur.ex = nxt.ex; cur.ey = nxt.ey; cur.ez = nxt.ez;
                            cur.step_f = nxt.step_f;
                            ++i;
                        }
                    }
                    dec.push_back(cur);
                }
                if (dec.size() >= orbit_segs.size()) {
                    break;
                }
                orbit_segs.swap(dec);
            }
        }
        pack_solid_and_lines(
            orbit_segs, 4, false,
            orbit_solid_verts, orbit_solid_indices, orbit_solid_role_ranges,
            nullptr, nullptr
        );
    }

    auto pack_line_subset = [&](const std::vector<std::int32_t>& idxs, float kind_val) {
        const std::int64_t m = static_cast<std::int64_t>(idxs.size());
        py::array_t<float> arr({m * 2LL, static_cast<std::int64_t>(kLineExtraStride)});
        float* ptr = arr.mutable_data();
        for (std::int64_t k = 0; k < m; ++k) {
            const std::int32_t i = idxs[static_cast<std::size_t>(k)];
            const float lf = static_cast<float>(layers[i]);
            const float sf = static_cast<float>(steps[i]);
            float* p0 = ptr + (2LL * k) * kLineExtraStride;
            p0[0] = starts[3 * i]; p0[1] = starts[3 * i + 1]; p0[2] = starts[3 * i + 2];
            p0[3] = lf; p0[4] = sf; p0[5] = kind_val;
            float* p1 = p0 + kLineExtraStride;
            p1[0] = ends[3 * i]; p1[1] = ends[3 * i + 1]; p1[2] = ends[3 * i + 2];
            p1[3] = lf; p1[4] = sf; p1[5] = kind_val;
        }
        return arr;
    };

    auto pack_marker_subset = [&](const std::vector<std::int32_t>& idxs, float radius, float kind_val) {
        const std::int64_t m = static_cast<std::int64_t>(idxs.size());
        py::array_t<float> arr({m * 6LL, static_cast<std::int64_t>(kLineExtraStride)});
        float* ptr = arr.mutable_data();
        for (std::int64_t k = 0; k < m; ++k) {
            const std::int32_t i = idxs[static_cast<std::size_t>(k)];
            const float cx = starts[3 * i], cy = starts[3 * i + 1], cz = starts[3 * i + 2];
            const float lf = static_cast<float>(layers[i]);
            const float sf = static_cast<float>(steps[i]);
            const float segs[6][3] = {
                {cx - radius, cy, cz}, {cx + radius, cy, cz},
                {cx, cy - radius, cz}, {cx, cy + radius, cz},
                {cx, cy, cz - radius}, {cx, cy, cz + radius},
            };
            for (int v = 0; v < 6; ++v) {
                float* pv = ptr + (6LL * k + v) * kLineExtraStride;
                pv[0] = segs[v][0]; pv[1] = segs[v][1]; pv[2] = segs[v][2];
                pv[3] = lf; pv[4] = sf; pv[5] = kind_val;
            }
        }
        return arr;
    };

    py::array_t<std::int64_t> out_role_counts({kNumRoles});
    py::array_t<double> out_role_len({kNumRoles});
    py::array_t<double> out_role_time({kNumRoles});
    py::array_t<double> out_role_fil_mm({kNumRoles});
    py::array_t<double> out_role_fil_g({kNumRoles});
    for (int r = 0; r < kNumRoles; ++r) {
        out_role_counts.mutable_data()[r] = role_counts[r];
        out_role_len.mutable_data()[r] = role_len[r];
        out_role_time.mutable_data()[r] = role_time[r];
        out_role_fil_mm.mutable_data()[r] = role_fil_mm[r];
        out_role_fil_g.mutable_data()[r] = role_fil_g[r];
    }
    py::array_t<std::int64_t> out_special_counts({5});
    py::array_t<double> out_special_time({5});
    for (int s = 0; s < 5; ++s) {
        out_special_counts.mutable_data()[s] = special_counts[s];
        out_special_time.mutable_data()[s] = special_time[s];
    }
    py::array_t<float> out_ranges({4, 2});
    float* rp = out_ranges.mutable_data();
    auto fix_range = [](float lo, float hi, float def_lo, float def_hi) -> std::pair<float, float> {
        if (lo > hi) return {def_lo, def_hi};
        if (hi - lo < 1.0e-5f) return {lo, lo + 1.0f};
        return {lo, hi};
    };
    auto rs = fix_range(min_spd, max_spd, 0.0f, 60.0f);
    auto rh = fix_range(min_h, max_h, 0.1f, 0.3f);
    auto rw = fix_range(min_w, max_w, 0.2f, 0.6f);
    auto rf = fix_range(min_flow, max_flow, 0.0f, 15.0f);
    rp[0] = rs.first; rp[1] = rs.second;
    rp[2] = rh.first; rp[3] = rh.second;
    rp[4] = rw.first; rp[5] = rw.second;
    rp[6] = rf.first; rp[7] = rf.second;

    py::dict result;
    result["solid_verts"] = solid_verts;
    result["solid_indices"] = solid_indices;
    result["solid_role_ranges"] = solid_role_ranges;
    result["orbit_solid_verts"] = orbit_solid_verts;
    result["orbit_solid_indices"] = orbit_solid_indices;
    result["orbit_solid_role_ranges"] = orbit_solid_role_ranges;
    result["line_verts"] = line_verts;
    result["line_role_ranges"] = line_role_ranges;
    result["travel_verts"] = pack_line_subset(travel_idx, 0.0f);
    result["retract_verts"] = pack_marker_subset(retract_idx, 0.35f, 1.0f);
    result["prime_verts"] = pack_marker_subset(prime_idx, 0.35f, 2.0f);
    result["wipe_verts"] = pack_line_subset(wipe_idx, 3.0f);
    result["seam_verts"] = pack_marker_subset(seam_idx, 0.22f, 4.0f);
    result["role_counts"] = out_role_counts;
    result["role_length_mm"] = out_role_len;
    result["role_time_s"] = out_role_time;
    result["role_filament_mm"] = out_role_fil_mm;
    result["role_filament_g"] = out_role_fil_g;
    result["special_counts"] = out_special_counts;
    result["special_time_s"] = out_special_time;
    result["scalar_ranges"] = out_ranges;
    result["sides"] = py::int_(sides);
    result["extrude_count"] = py::int_(total_extrude);
    return result;
}

PYBIND11_MODULE(five_axis_slicer_native, m) {
    m.doc() = "Native C++17 acceleration kernels for 5AxisSclicer.";
    m.def(
        "build_preview_index",
        &build_preview_index,
        py::arg("timeline_layers"),
        py::arg("segment_step_indices"),
        py::arg("layer_min"),
        py::arg("layer_max")
    );
    m.def(
        "profile_to_segments_distance_batch",
        &profile_to_segments_distance_batch,
        py::arg("tip"),
        py::arg("axis"),
        py::arg("profile"),
        py::arg("starts"),
        py::arg("ends")
    );
    m.def(
        "solve_xyzac_rotary_batch",
        &solve_xyzac_rotary_batch,
        py::arg("nax"),
        py::arg("a_off"),
        py::arg("a_lo"),
        py::arg("a_hi"),
        py::arg("c_off"),
        py::arg("c_lo"),
        py::arg("c_hi"),
        py::arg("c_eq_lo"),
        py::arg("c_eq_hi"),
        py::arg("has_pref"),
        py::arg("pref_a"),
        py::arg("pref_c")
    );
    m.def(
        "check_ipw_and_obstacle_collisions",
        &check_ipw_and_obstacle_collisions,
        py::arg("tp_pos"),
        py::arg("tp_axis"),
        py::arg("mot_pos"),
        py::arg("mot_axis"),
        py::arg("is_dep"),
        py::arg("bead_rad"),
        py::arg("profile"),
        py::arg("obs_bounds"),
        py::arg("obs_is_sub"),
        py::arg("sample_error"),
        py::arg("check_ipw"),
        py::arg("stop_on_collision"),
        py::arg("checkpoint") = py::none()
    );
    m.def(
        "build_prusaslicer_path_buffers",
        &build_prusaslicer_path_buffers,
        py::arg("starts"),
        py::arg("ends"),
        py::arg("layers"),
        py::arg("steps"),
        py::arg("move_codes"),
        py::arg("role_codes"),
        py::arg("feedrates"),
        py::arg("delta_es"),
        py::arg("widths"),
        py::arg("heights"),
        py::arg("axes"),
        py::arg("spatial"),
        py::arg("requested_sides") = 6,
        py::arg("filament_diameter_mm") = 1.75,
        py::arg("filament_density_g_cm3") = 1.24
    );
}
