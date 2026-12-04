import xarray as xr
# import cf_xarray as cf
import pandas as pd
import dash_design_kit as ddk
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import csv
import re
import math
import numpy as np

from portal_core.utils.logger import app_logger as log
import logging

def make_preview(file, var_colors=None):

    var_colors = var_colors or {}
    previous_level = log.getEffectiveLevel()
    log.setLevel(logging.ERROR)

    previous_level = log.getEffectiveLevel()
    log.setLevel(logging.ERROR)

    try:
        cards = []
        if file.endswith('.nc'):
            try:
                ds_ctx = xr.open_dataset(file)
            except Exception as e:
                return [ddk.Card(children=[ddk.CardHeader(title='netCDF error opening the file.'), str(e)])]

            with ds_ctx as ds:
                ds = ds.squeeze()
                dsg_type = ds.attrs.get('cdm_data_type')
                if not dsg_type:
                    return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'No cdm_data_type attribute.'])]

                if 'profile' in dsg_type.lower():
                    vertical = []
                    times = []
                    for var in ds.variables:
                        if 'depth' in var.lower() or 'pres' in var.lower():
                            vertical.append(var)
                        if 'time' in var.lower():
                            times.append(var)

                    depth = vertical[0] if vertical else None
                    if depth is None:
                        return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'Data type is profile, but no depth or pressure variable found.'])]

                    time = 'time' if 'time' in times else (times[0] if times else None)
                    if time is None:
                        return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'Data type is profile, but no time variable found.'])]

                    profile_id = None
                    if 'profile_id' in ds.cf.cf_roles:
                        profile_id = ds.cf.cf_roles['profile_id'][0]
                    if profile_id is None:
                        return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'Data type is profile, but no profile id variable found.'])]

                    variables = [
                        var for var in ds.data_vars
                        if ds[var].dtype.kind in 'iuf' and var not in {profile_id, depth, time}
                    ]
                    if not variables:
                        return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'No numeric data variables found.'])]

                    pid_values = pd.Index(ds[profile_id].values).unique()
                    profile_count = len(pid_values)
                    first_id = pid_values[0]

                    per_plot = max(1, math.ceil(50_000 / len(variables)))
                    rows = math.ceil(len(variables) / 3)
                    figure = make_subplots(rows=rows, cols=3, subplot_titles=variables, row_heights=rows * [1 / rows])
                    row = 1
                    column = 1

                    for var in variables:
                        needed = list(dict.fromkeys([profile_id, time, depth, var]))
                        try:
                            var_df = ds[needed].to_dataframe().reset_index()
                        except Exception:
                            var_df = ds[[var]].to_dataframe().reset_index()

                        if profile_id in var_df.columns:
                            first_prof_df = var_df.loc[var_df[profile_id] == first_id]
                            if not first_prof_df.empty:
                                var_df = first_prof_df

                        var_df = var_df.dropna(subset=[var])
                        if len(var_df) > per_plot:
                            var_df = var_df.sample(n=per_plot)

                        hover_cols = [c for c in [profile_id, time, depth, var] if c in var_df.columns]
                        hover_text = var_df.apply(lambda r: expression(r, hover_cols), axis=1) if not var_df.empty else []

                        plot = go.Scattergl(
                            x=var_df[time] if time in var_df.columns else [],
                            y=var_df[depth] if depth in var_df.columns else [],
                            mode='markers',
                            text=hover_text,
                            hoverinfo='text',
                            marker=dict(
                                color=var_df[var] if not var_df.empty else [],
                                colorscale='Viridis',
                                showscale=False,
                            ),
                        )
                        figure.add_trace(plot, row=row, col=column)
                        column += 1
                        if column == 4:
                            column = 1
                            row += 1

                    figure.update_layout(
                        height=350 * rows,
                        margin={'t': 60},
                        coloraxis_showscale=False,
                        showlegend=False,
                        title=f'Preview of first profile of {profile_count} profiles.',
                    )
                    figure.update_yaxes(autorange='reversed')
                    cards.append(ddk.Graph(figure=figure))
                    return cards

                elif (
                    'timeseries' in dsg_type.lower()
                    or 'trajectory' in dsg_type.lower()
                    or dsg_type.strip().lower() == 'station'
                ):
                    times = [var for var in ds.variables if 'time' in var.lower()]
                    time_name = 'time' if 'time' in times else (times[0] if times else None)
                    if time_name is None:
                        return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'Could not determine the time variable for timeseries.'])]

                    variables = [
                        var for var in ds.data_vars
                        if ds[var].dtype.kind in 'iuf' and time_name in ds[var].dims and ds[var].size > 0
                    ]
                    if not variables:
                        return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'No numeric time-series variables found.'])]

                    per_plot = max(1, math.ceil(50_000 / len(variables)))
                    rows = math.ceil(len(variables) / 3)
                    figure = make_subplots(rows=rows, cols=3, subplot_titles=variables, row_heights=rows * [1 / rows])
                    row = 1
                    column = 1

                    for var in variables:
                        da = ds[var]
                        # Pre-stride along time if raw array is huge before converting to DataFrame
                        time_len = da.sizes.get(time_name, 0)
                        if time_len > per_plot * 4:
                            step = max(1, time_len // (per_plot * 2))
                            da = da.isel({time_name: slice(None, None, step)})

                        var_df = da.to_dataframe(name=var).reset_index().dropna(subset=[var])
                        if len(var_df) > per_plot:
                            var_df = var_df.sample(n=per_plot).sort_values(by=time_name)

                        extra_dims = [d for d in da.dims if d != time_name and d in var_df.columns]
                        hover_cols = [time_name] + extra_dims + [var]
                        hover_text = var_df.apply(lambda r: expression(r, hover_cols), axis=1) if not var_df.empty else []

                        trace_kwargs = dict(
                            x=var_df[time_name] if time_name in var_df.columns else [],
                            y=var_df[var],
                            mode='markers',
                            text=hover_text,
                            hoverinfo='text',
                        )
                        if var in var_colors:
                            trace_kwargs['marker'] = dict(color=var_colors[var])

                        plot = go.Scattergl(**trace_kwargs)
                        figure.add_trace(plot, row=row, col=column)
                        column += 1
                        if column == 4:
                            column = 1
                            row += 1

                    figure.update_layout(height=350 * rows, margin={'t': 30}, coloraxis_showscale=False, showlegend=False)
                    cards.append(ddk.Graph(figure=figure))
                    return cards

                elif 'point' in dsg_type.lower():
                    return ['a point data set']
                else:
                    return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), f'Unknown geometry type: {dsg_type}'])]

        elif file.endswith('.csv'):
            log.debug(f'[make_preview] Opending file {file}')
            skips, header_rows = find_data_start(file)
            log.debug(f'[make_preview] Skipping {skips}')
            try:
                df = pd.read_csv(file, skiprows=skips)
            except Exception as e:
                return [ddk.Card(children=[ddk.CardHeader(title='Error opening the file.'), str(e)])]
            df.rename(columns=lambda c: re.sub('[^a-zA-Z0-9 ]', '_', c), inplace=True)
            columns = list(df.columns)
            time_col = [item for item in columns if 'time' in item.lower()]
            date_col = [item for item in columns if 'date' in item.lower()]
            time_name = time_col[0] if time_col else None
            date_name = date_col[0] if date_col else None
            time_column = time_name if time_name is not None else date_name
            if time_column is None:
                return [ddk.Card(children=[ddk.CardHeader(title='No preview available.'), 'Unable to find time or date column.'])]
            df = df.sort_values([time_column])
            variables = [c for c in df.columns if c != time_column]
            rows = math.ceil(len(variables) / 3)
            figure = make_subplots(rows=rows, cols=3, subplot_titles=variables, row_heights=rows * [1 / rows])
            row = 1
            column = 1
            for var in variables:
                limit = max(1, math.ceil(50_000 / len(variables)))
                sample_df = df if df.shape[0] < limit else df[[time_column, var]].sample(n=limit)
                sample_df = sample_df.sort_values([time_column])
                plot = px.scatter(
                    sample_df,
                    x=time_column,
                    y=var,
                    hover_data=[time_column, var],
                )
                plot.update_layout(showlegend=False)
                traces = list(plot.select_traces())
                figure.add_traces(traces, row, column)
                column += 1
                if column == 4:
                    column = 1
                    row += 1
            figure.update_layout(height=350 * rows, margin={'t': 20}, showlegend=False)
            cards.append(ddk.Graph(figure=figure))
            return cards
        else:
            cards = ["No preview available."]
        return cards
    except Exception as e:
        return [ddk.Card(children=[ddk.CardHeader(title='Preview Error'), f'Unable to render preview: {e}'])]
    finally:
        log.setLevel(previous_level)

def expression(row, svars):
    text = ''
    for var in svars:
        text = text + f'{var}={row[var]}<br>'
    return text

def count_headers(filename, max_header_rows=2):
    sniffer = csv.Sniffer()
    header_rows = 0
    for offset in range(max_header_rows):
        sample = sample_lines(filename, offset, max_header_rows)
        if (sniffer.has_header(sample)):
            header_rows = header_rows + 1
    return header_rows


def sample_lines(filename, start, sample_size):
    sample = ''
    with open(filename,"r") as fp:
        for i in range(start):
            discard = fp.readline()
        for i in range(sample_size):
            sample = sample + fp.readline()
    return sample


def stratified_sample_2cols(df, col1, col2, time_column, size_percent):
    """
    Generates a stratified random sample from a Pandas DataFrame,
    based on the combination of two columns, with a defined percentage
    of the total number of points. 
    
    Also keep only about half the profiles, by keeping only half the times.

    Args:
        df (pd.DataFrame): The input DataFrame.
        col1 (str): The name of the first column for stratification.
        col2 (str): The name of the second column for stratification.
        size_percent (float): The desired sample size as a percentage of the total data, e.g., 0.2 for 20%.

    Returns:
        pd.DataFrame: A DataFrame containing the stratified sample.
    """
    if not 0 < size_percent <= 1:
        raise ValueError("size_percent must be between 0 and 1")

    # Combine the two columns to create unique groups
    df['combined_group'] = df[col1].astype(str) + '_' + df[col2].astype(str)

    # Calculate the sample size per group, ensuring it's at least 1
    sample_size_per_group = np.maximum(1, (df['combined_group'].value_counts(normalize=True) * len(df) * size_percent).round().astype(int))

    sampled_df = df.groupby('combined_group', group_keys=False).apply(lambda x: x.sample(n=min(len(x), sample_size_per_group[x.name])))

    # Only keep about half the times

    times = sampled_df[time_column].unique()
    sample_times = times[::2]

    sampled_df = sampled_df.loc[sampled_df['time'].isin(sample_times)]

    sampled_df = sampled_df.drop(columns=['combined_group'])

    return sampled_df


def find_data_start(csv_filepath):
    """
    Examines a CSV file with potential random text at the top and finds the row where the data starts.

    Args:
        csv_filepath (str): The path to the CSV file.

    Returns:
        int: The row number (0-based index) where the data starts, or None if no valid data is found.
    """
    skips = []
    headers = []
    try:
        header_count = -1
        max_row_len = -1
        with open(csv_filepath, 'r', newline='', encoding='utf-8') as csvfile:
            reader = csv.reader(csvfile)
            row_num = 0
            for row in reader:
                if row:  # Check if the row is not empty
                    try:
                        if len(row) > max_row_len:
                            max_row_len = len(row)
                        # Attempt to convert the first element of the row to a number (or some other data type)
                        # to determine if it is a header or data row.
                        row_floats = 0
                        for item in row:
                            try:
                                float(item)
                                row_floats = row_floats + 1
                            except:
                                pass
                        if row_floats/len(row) > .5:
                            log.debug('[make_preview] breaking')
                            header_count = row_num - 1 # if the prior check does not throw an error, we have found the data.
                            break # I hate this, but we have more work to do
                    except (ValueError, IndexError):
                        # If conversion fails or the row is empty, it's likely a header or random text.
                        pass
                row_num += 1
            csvfile.seek(0)
            reader = csv.reader(csvfile)
            row_num = 0
            for row in reader:
                if len(row) < max_row_len:
                    skips.append(row_num)
                else:
                    log.debug(row)
                    log.debug('[make_preview] blank entries', row.count(''))
                    if row.count('') == 0:
                        log.debug('[make_preview] adding to headers')
                        headers.append(row_num)
                    else:
                        log.debug('[make_preview] adding to skips')
                        skips.append(row_num)
                row_num += 1
                if row_num > header_count:
                    break
            return skips, headers
    except FileNotFoundError:
        log.debug(f"Error: File not found at {csv_filepath}")
        return skips, headers
    except Exception as e:
        log.debug(f"An unexpected error occurred: {e}")
        return skips, headers