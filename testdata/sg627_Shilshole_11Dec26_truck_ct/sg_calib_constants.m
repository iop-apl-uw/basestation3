%%% Establishes glider calibration constants.

%%% This file is an example as well as documentation.
%%% Lines prefixed with a single % are disabled parameters - the nominal/default
%%% value is on the right hand side; delete the leading "% " to enable.
%%% Lines prefixed with %%% (like this one) are explanations only, not parameters.
%%% Note - this file MUST be changed apprpriately for your vehicle and mission

%%% REQUIRED
id_str = '627';

%%% REQUIRED
mission_title ='Shilshole 11-Dec-2026';

%%% REQUIRED
mass = 54.283; % (kg) scale weight


%%% Optional - WMO id assigned to this deployment, if any (e.g. 'a8xx1234'; may be
%%% preceded with 'Q' if data may go to TESAC, hence the string requirement)
% wmo_id = '';

%%% Correction factor to apply to truck depth to compensate for data with incorrect pressure slope
%%% Only change this if you are sure your dataset has this issue
% depth_slope_correction = 1.0;

%%% Smooth the truck (main pressure sensor) pressure/depth signal using a
%%% median + Savitzky-Golay hybrid filter. Set to 1 to enable. This also feeds
%%% forward into salinity/density/sound-velocity corrections and FlightModel
%%% fits, not just the displayed depth/pressure - the pre-processing signal is
%%% preserved as the pressure_raw netCDF variable.
% smooth_truck_pressure = 0;
% smooth_truck_pressure_window_secs = 42.0;
% smooth_truck_pressure_polyorder = 3;


%%% NOTE:
%%% FlightModel will supply
%%%
%%%  volmax, vbdbias, hd_a, hd_b, hd_c, hd_s, rho0, abs_compress, therm_expan, temp_ref
%%%
%%% ignoring any settings here and issue a warning, unless
%%% --skip_flight_model is set, in which case processing will use these
%%% variables. To suppress warnings about these variables, insert FM_ignore anywhere in a comment on the same
%%% line as the variable
%%%
%%% The commented values below are nominal defaults for a stock Seaglider
%%% (from FlightModel.get_FM_defaults()), shown for reference - they are not
%%% used unless --skip_flight_model is set and the lines are uncommented.
% volmax = 51436.6; % [cc] hull displaced volume at neutral buoyancy (vehicle-specific; derived from mass/rho0)
% vbdbias = 0.0; % [cc] VBD bias/offset
% hd_a = 3.548133892336e-03; % [1/deg] lift coefficient
% hd_b = 1.1220184543020e-02; % drag coefficient
% hd_c = 5.7e-06; % [1/deg^2] induced drag coefficient
% hd_s = -0.25; % dimensionless hydrodynamic shape scaling factor (Hubbard 1990)
% rho0 = 1027.5; % [kg/m^3] reference seawater density
% abs_compress = 4.1e-06; % [m^3/dbar] hull compressibility
% therm_expan = 7.05e-05; % [m^3/degC] hull thermal expansion
% temp_ref = 15.0; % [degC] typical temperature where ballasted

%%%
%%% Parms affecting basestation processing
%%%
%%% The allowable horizontal position error (HPE) in GPS fixes.  GPS fixes with measured HPE values greater
%%% then this value are not usable in surface dift and/or depth averaged current calculations
% GPS_position_error = 100;


%%%
%%% Sensor bias corrections - apply only if you have independent evidence
%%% (e.g. bench comparison, post-mission validation) that a sensor is offset
%%%
% depth_bias = 0; % [m] depth bias because of a flakey or mis-tared pressure sensor
% cond_bias = 0; % [S/m] conductivity bias
% temp_bias = 0; % [deg C] temperature bias
% pitchbias = 0; % [deg] pitch sensor bias
% rollbias = 0; % [deg] roll sensor bias
%%%

%%%
%%% Quality control (QC) bounds - control the standard basestation QC tests.
%%% Defaults below follow Carnes, 'Lager Manual v1.0' (2008) and Schmid, et al.,
%%% 'The Real-Time Data Management System for Argo Profiling Float Observations'
%%% (JAOT 2007). Rarely need changing.
%%%
% QC_bound_action = 4; % QC_BAD - what QC to assert when a bound is exceeded
% QC_spike_action = 8; % QC_INTERPOLATED - what QC to assert when a spike is detected
% QC_temp_min = -2.5; % [deg C]
% QC_temp_max = 43.0; % [deg C]
% QC_temp_spike_depth = 500.0; % [m] depth separating shallow/deep spike tests
% QC_temp_spike_shallow = 0.05; % [deg C/m] allowable temperature spike above QC_temp_spike_depth
% QC_temp_spike_deep = 0.01; % [deg C/m] allowable temperature spike below QC_temp_spike_depth
% QC_cond_min = 0.0; % [S/m]
% QC_cond_max = 10.0; % [S/m]
% QC_cond_spike_depth = 500.0; % [m] depth separating shallow/deep spike tests
% QC_cond_spike_shallow = 0.006; % [S/m/m] allowable conductivity spike above QC_cond_spike_depth
% QC_cond_spike_deep = 0.001; % [S/m/m] allowable conductivity spike below QC_cond_spike_depth
% QC_salin_min = 19.0; % [PSU]
% QC_salin_max = 45.0; % [PSU]
% QC_overall_ctd_percentage = 0.3; % maximum fraction of CTD data that can be QC_BAD
% QC_overall_speed_percentage = 0.2; % minimum fraction of good speeds needed to trust HDM speeds
%%%


%%% Sparton compass pitch/roll correction coefficients (optional, rarely used -
%%% only needed to invert a correction already applied onboard)
% sparton_pitch0 = 0.0;
% sparton_pitch1 = 0.0;
% sparton_pitch2 = 0.0;
% sparton_pitch3 = 0.0;
% sparton_roll0 = 0.0;
% sparton_roll1 = 0.0;
% sparton_roll2 = 0.0;
% sparton_roll3 = 0.0;
%%%

%%%
%%% Seabird un-pumped CT
%%%

%%% REQUIRED - use the correct values from the Seabird cal sheet

% calibcomm = 'SBE s/n 0293, calibration 31-Jul-2025';
t_g =  4.40623779e-03;
t_h =  6.39569060e-04;
t_i =  2.60017311e-05;
t_j =  3.15392453e-06;
c_g = -9.74513760e+00;
c_h =  1.12310224e+00; 
c_i = -1.54971537e-03;
c_j =  2.01229464e-04;
cpcor = -9.57e-08 ;
ctcor =  3.25e-06 ;
sbe_cond_freq_C0    = 2949.38;


%%%
%%% RBR tridente
%%%

%%% The correct form of this parameter is generated by running
%%%    /opt/basestation/bin/python /usr/local/basestation3/tools/GetTridenteChannels.py <selftest>
%%% where selftest is a selftest capture file that contains the tridente meta data.

%%% This parameter is only used to annotate tridente plots
calibcomm_tridentebb700chla470fdom365='RBRtridente serialnum:241985 backscatter_00:2026-03-27T15:08:51Z chlorophyll_00:2026-03-25T19:53:46Z fdom_00:2026-03-26T13:57:37Z';

%%%
%%% Aanderaa Optode
%%%

%%% The parameters needed to correct the aanderaa optode output can be obtained by running
%%%    /opt/basestation/bin/python /usr/local/basestation3/tools/GetOptodeConstants.py <selftest>
%%% where selftest is a selftest capture file that contains the aanderaa optode meta data.

calibcomm_optode = 'Optode 4831 SN: 595  Foil ID: 1517 calibrated 07/25/2025'
optode_PhaseCoef0 = -0.925;
optode_PhaseCoef1 = 1;
optode_PhaseCoef2 = 0;
optode_PhaseCoef3 = 0;
optode_ConcCoef0 = -1.97872;
optode_ConcCoef1 = 1.22878;


optode_FoilCoefA0 = -2.67928e-06;
optode_FoilCoefA1 = -7.4836e-06;
optode_FoilCoefA2 = 0.00196001;
optode_FoilCoefA3 = -0.207285;
optode_FoilCoefA4 = 0.000601246;
optode_FoilCoefA5 = -6.60427e-07;
optode_FoilCoefA6 = 11.1802;
optode_FoilCoefA7 = -0.0514806;
optode_FoilCoefA8 = 6.8985e-05;
optode_FoilCoefA9 = 8.46501e-07;
optode_FoilCoefA10 = -314.351;
optode_FoilCoefA11 = 2.05112;
optode_FoilCoefA12 = -0.00298703;
optode_FoilCoefA13 = -4.44977e-06;

optode_FoilCoefB0 = -1.86135e-06;
optode_FoilCoefB1 = 3814.9;
optode_FoilCoefB2 = -32.2281;
optode_FoilCoefB3 = -0.1678;
optode_FoilCoefB4 = 0.0189482;
optode_FoilCoefB5 = -0.000690143;
optode_FoilCoefB6 = 1.04269e-05;
optode_FoilCoefB7 = 0;
optode_FoilCoefB8 = 0;
optode_FoilCoefB9 = 0;
optode_FoilCoefB10 = 0;
optode_FoilCoefB11 = 0;
optode_FoilCoefB12 = 0;
optode_FoilCoefB13 = 0;

optode_SVU_enabled = 1;

optode_SVUCoef0 = 0.00357703;
optode_SVUCoef1 = 0.000151175;
optode_SVUCoef2 = 2.80811e-06;
optode_SVUCoef3 = 233.877;
optode_SVUCoef4 = -0.27878;
optode_SVUCoef5 = -57.6821;
optode_SVUCoef6 = 4.53682;

%%% 
%%% QSP2150
%%%

calibcomm_qsp = 'Biospherical QSP2150A SN 50225, mode C (in water), cal 0.001034 V/(uE/m2/sec)';
qsp_mode = 'C';
qsp_cal_factor = 0.001034;
qsp_immersion = 0.566400;
qsp_dark = 0.010313;
qsp_units = 'uE/m2/sec';
