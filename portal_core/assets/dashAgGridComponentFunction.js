var dagcomponentfuncs = window.dashAgGridComponentFunctions = window.dashAgGridComponentFunctions || {};

// ===================================================================
// SHARED PORTAL DROPDOWN STYLES & HOOK
// ===================================================================
var DROPDOWN_MENU_STYLE = {
    position: 'fixed',
    background: '#1e1e1e',
    border: '2px solid #00d2ff',
    borderRadius: '6px',
    boxShadow: '0 8px 32px rgba(0, 210, 255, 0.25)',
    width: 'max-content',
    minWidth: '240px',
    zIndex: 99999,
    overflow: 'hidden',
};

function getDropdownItemStyle(options) {
    var enabled = options.enabled !== false;
    var hovered = !!options.hovered;
    var baseColor = options.color || '#aaa';
    var hoverColor = options.hoverColor || '#00d2ff';
    var hoverBg = options.hoverBg || 'rgba(56, 217, 169, 0.08)';
    return {
        display: 'flex',
        alignItems: 'center',
        gap: '10px',
        background: enabled && hovered ? hoverBg : 'none',
        border: 'none',
        color: !enabled ? '#777' : (hovered ? hoverColor : baseColor),
        cursor: enabled ? 'pointer' : 'default',
        fontSize: '12px',
        padding: '9px 14px',
        textAlign: 'left',
        width: '100%',
        opacity: enabled ? 1 : 0.5,
    };
}

function getDropdownTriggerStyle(variant) {
    var isSubmit = variant === 'submit';
    return {
        display: 'inline-flex',
        alignItems: 'center',
        gap: '4px',
        background: isSubmit ? 'rgba(56,217,169,0.05)' : 'rgba(255,255,255,0.04)',
        border: isSubmit ? '2px solid rgba(56,217,169,0.6)' : '2px solid #666',
        borderRadius: '4px',
        color: isSubmit ? '#38d9a9' : '#aaa',
        cursor: 'pointer',
        fontSize: '12px',
        fontWeight: '500',
        padding: '2px 6px',
        whiteSpace: 'nowrap',
    };
}

function renderDropdownCaret(open) {
    return React.createElement(
        'span',
        {
            style: {
                fontSize: '9px',
                opacity: 0.6,
                display: 'inline-block',
                transform: open ? 'rotate(180deg)' : 'rotate(0deg)',
                transition: 'transform 0.15s',
            },
        },
        '▾'
    );
}

function getPortalTarget() {
    var pastSub = document.getElementById('past-submissions');
    if (pastSub && pastSub.parentElement) {
        return pastSub.parentElement;
    }
    return document.getElementById('_dash-app-content') || document.body;
}

function usePortalDropdown(open, setOpen, estimatedHeight, deps) {
    const [menuPos, setMenuPos] = React.useState(null);
    const wrapperRef = React.useRef(null);
    const buttonRef = React.useRef(null);
    const menuRef = React.useRef(null);

    React.useLayoutEffect(function () {
        if (!open || !buttonRef.current) return;

        function updatePosition() {
            const rect = buttonRef.current.getBoundingClientRect();
            const spaceBelow = window.innerHeight - rect.bottom;
            const dropUp = spaceBelow < estimatedHeight && rect.top > estimatedHeight;
            const right = Math.max(8, window.innerWidth - rect.right);

            setMenuPos(
                dropUp
                    ? { bottom: window.innerHeight - rect.top + 5, top: 'auto', right: right }
                    : { top: rect.bottom + 5, bottom: 'auto', right: right }
            );
        }

        updatePosition();
        window.addEventListener('resize', updatePosition);
        return function () { window.removeEventListener('resize', updatePosition); };
    }, [open, estimatedHeight].concat(deps || []));

    React.useEffect(function () {
        if (!open) return;

        function handleClickOutside(e) {
            const inWrapper = wrapperRef.current && wrapperRef.current.contains(e.target);
            const inMenu = menuRef.current && menuRef.current.contains(e.target);
            if (!inWrapper && !inMenu) setOpen(false);
        }
        function handleScroll() { setOpen(false); }
        function handleKeyDown(e) { if (e.key === 'Escape') setOpen(false); }

        document.addEventListener('mousedown', handleClickOutside);
        window.addEventListener('scroll', handleScroll, true);
        document.addEventListener('keydown', handleKeyDown);
        return function () {
            document.removeEventListener('mousedown', handleClickOutside);
            window.removeEventListener('scroll', handleScroll, true);
            document.removeEventListener('keydown', handleKeyDown);
        };
    }, [open, setOpen]);

    function renderMenu(content, extraStyle) {
        if (!open || !menuPos) return null;
        const menuNode = React.createElement(
            'div',
            {
                ref: menuRef,
                style: Object.assign(
                    {},
                    DROPDOWN_MENU_STYLE,
                    { top: menuPos.top, bottom: menuPos.bottom, right: menuPos.right },
                    extraStyle || {}
                ),
            },
            content
        );
        const hasPortal =
            typeof window.ReactDOM !== 'undefined' &&
            typeof window.ReactDOM.createPortal === 'function';
        return hasPortal ? window.ReactDOM.createPortal(menuNode, getPortalTarget()) : menuNode;
    }

    return { wrapperRef: wrapperRef, buttonRef: buttonRef, renderMenu: renderMenu };
}

// ===================================================================
// 1. EDIT DROPDOWN BUTTON
// ===================================================================
dagcomponentfuncs.EditDropdownButton = function (props) {
    const [open, setOpen] = React.useState(false);
    const [hoveredKey, setHoveredKey] = React.useState(null);
    const [, forceUpdate] = React.useReducer(function (x) { return x + 1; }, 0);
    const dropdown = usePortalDropdown(open, setOpen, 210);

    React.useEffect(function () {
        const node = props.node;
        if (!node || typeof node.addEventListener !== 'function') return;
        function onDataChanged() { forceUpdate(); }
        node.addEventListener('dataChanged', onDataChanged);
        return function () {
            if (typeof node.removeEventListener === 'function') {
                node.removeEventListener('dataChanged', onDataChanged);
            }
        };
    }, [props.node]);

   const rowData = (props.node && props.node.data) || props.data || {};
    const generatedFiles = Array.isArray(rowData.generated) ? rowData.generated : [];
    const hasGenerated = generatedFiles.length > 0;
    const netcdfExportEnabled = Boolean(
        document.getElementById('portal-netcdf-export-enabled')
    );

    function handleSelect(target) {
        setOpen(false);
        window.dash_clientside.set_props('edit-click-store', {
            data: { db_id: props.node.id, target: target },
        });
    }

    function handleDownloadNetcdf() {
        if (!hasGenerated || !netcdfExportEnabled) return;
        setOpen(false);
        let prefix = window.location.pathname || '/';
        const cfgEl = document.getElementById('_dash-config');
        if (cfgEl && cfgEl.textContent) {
            try {
                const parsed = JSON.parse(cfgEl.textContent);
                if (parsed && parsed.requests_pathname_prefix) {
                    prefix = parsed.requests_pathname_prefix;
                }
            } catch (e) {}
        }
        if (!prefix.endsWith('/')) prefix += '/';
        const url = prefix + 'edited-netcdf/' + encodeURIComponent(props.node.id) + '?ts=' + Date.now();
        const link = document.createElement('a');
        link.href = url;
        link.setAttribute('download', '');
        link.style.display = 'none';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
    }

    const menuItems = [
        { target: 'metadata', icon: '✏️', label: 'Metadata' },
        { target: 'step-1', icon: '📄', label: 'Data Files' },
        { target: 'step-2', icon: '📎', label: 'Supplemental Files' },
    ];

    let menuContent = menuItems.map(function (item) {
        return React.createElement(
            'button',
            {
                key: item.target,
                onClick: function () { handleSelect(item.target); },
                onMouseEnter: function () { setHoveredKey(item.target); },
                onMouseLeave: function () { setHoveredKey(null); },
                style: getDropdownItemStyle({ enabled: true, hovered: hoveredKey === item.target }),
            },
            React.createElement('span', { style: { fontSize: '13px', width: '18px', textAlign: 'center' } }, item.icon),
            React.createElement('span', null, item.label)
        );
    });

    if (netcdfExportEnabled) {
        menuContent = menuContent.concat([
            React.createElement('div', {
                key: 'divider',
                style: { height: '1px', backgroundColor: 'rgba(0, 210, 255, 0.22)', margin: '0' },
            }),
            React.createElement(
                'button',
                {
                    key: 'download-nc',
                    onClick: hasGenerated ? handleDownloadNetcdf : null,
                    onMouseEnter: hasGenerated ? function () { setHoveredKey('download-nc'); } : null,
                    onMouseLeave: hasGenerated ? function () { setHoveredKey(null); } : null,
                    title: hasGenerated
                        ? 'Download metadata-patched NetCDF (.nc)'
                        : 'Open Metadata and click Save to generate the patched NetCDF first',
                    style: getDropdownItemStyle({
                        enabled: hasGenerated,
                        hovered: hasGenerated && hoveredKey === 'download-nc',
                        color: '#38d9a9',
                        hoverColor: '#00d2ff',
                    }),
                },
                React.createElement('span', null, hasGenerated ? 'Download Edited NetCDF' : 'Edited NetCDF Not Ready')
            ),
        ]);
    }

    return React.createElement(
        'div',
        { ref: dropdown.wrapperRef, style: { position: 'relative', display: 'inline-block', zIndex: open ? 1000 : 1 } },
        React.createElement(
            'button',
            {
                ref: dropdown.buttonRef,
                onClick: function () { setOpen(function (o) { return !o; }); },
                style: getDropdownTriggerStyle('edit'),
            },
            'Edit ',
            renderDropdownCaret(open)
        ),
        dropdown.renderMenu(menuContent, { minWidth: '220px' })
    );
};

// ===================================================================
// 2. SUBMIT DROPDOWN BUTTON
// ===================================================================
dagcomponentfuncs.SubmitDropdownButton = function (props) {
    const [open, setOpen] = React.useState(false);
    const [destinations, setDestinations] = React.useState([]);
    const [hoveredKey, setHoveredKey] = React.useState(null);
    const estimatedHeight = (destinations.length * 44) + 16;
    const dropdown = usePortalDropdown(open, setOpen, estimatedHeight, [destinations.length]);

    function handleSelect(destination) {
        setOpen(false);
        window.dash_clientside.set_props('archive-click-store', {
            data: { db_id: props.node.id, destination: destination },
        });
    }

    React.useEffect(function () {
        fetch('archives-config')
            .then(function (r) { return r.json(); })
            .then(function (data) { setDestinations(data); })
            .catch(function (err) { console.error('Failed to load archive config:', err); });
    }, []);

    const menuContent = destinations.map(function (dest) {
        return React.createElement(
            'button',
            {
                key: dest.key,
                onClick: dest.enabled ? function () { handleSelect(dest.key); } : null,
                onMouseEnter: dest.enabled ? function () { setHoveredKey(dest.key); } : null,
                onMouseLeave: dest.enabled ? function () { setHoveredKey(null); } : null,
                style: getDropdownItemStyle({
                    enabled: !!dest.enabled,
                    hovered: dest.enabled && hoveredKey === dest.key,
                }),
            },
            React.createElement('span', { style: { fontSize: '13px', width: '18px', textAlign: 'center' } }, dest.icon),
            React.createElement(
                'div',
                { style: { display: 'flex', flexDirection: 'column' } },
                React.createElement('span', null, dest.label),
                dest.sub && React.createElement('span', { style: { fontSize: '10px', color: '#444', marginTop: '1px' } }, dest.sub)
            )
        );
    });

    return React.createElement(
        'div',
        { ref: dropdown.wrapperRef, style: { position: 'relative', display: 'inline-block', zIndex: open ? 1000 : 1 } },
        React.createElement(
            'button',
            {
                ref: dropdown.buttonRef,
                onClick: function () { setOpen(function (o) { return !o; }); },
                style: getDropdownTriggerStyle('submit'),
            },
            'Submit ',
            renderDropdownCaret(open)
        ),
        dropdown.renderMenu(menuContent, { minWidth: '240px' })
    );
};

// ===================================================================
// 3. DATA FILE LIST RENDERER
// ===================================================================
dagcomponentfuncs.DataFileListRenderer = function (props) {
    if (!props.value || props.value.length === 0) {
        return React.createElement(
            'span',
            {
                style: {
                    color: '#aaa',
                    fontStyle: 'italic',
                    fontSize: '0.88em',
                    lineHeight: '1.25',
                    whiteSpace: 'normal',
                    display: 'inline-block',
                }
            },
            'No data file'
        );
    }

    var fileItems = props.value.map(function(filename) {
        function onFileClick(e) {
            e.stopPropagation();
            window.dash_clientside.set_props("file-click-store", {
                data: { filename: filename, db_id: props.node.id, colId: props.column.colId, ts: Date.now() }
            });
        }

        return React.createElement('div', {
            onClick: onFileClick,
            style: {
                backgroundColor: '#e3f2fd', border: '1px solid #90caf9', borderRadius: '4px',
                padding: '2px 10px',
                marginBottom: '4px', cursor: 'pointer',
                width: 'fit-content', maxWidth: '100%',
                fontSize: '0.9em', fontWeight: '500', color: '#0d47a1',
                display: 'flex', alignItems: 'center', overflow: 'hidden', minWidth: 0,
                boxSizing: 'border-box'
            },
            title: filename,
            onMouseOver: function(e){ e.currentTarget.style.backgroundColor = '#bbdefb'; },
            onMouseOut:  function(e){ e.currentTarget.style.backgroundColor = '#e3f2fd'; }
        },
            React.createElement('div', {style: { 
                display: 'flex', flexDirection: 'column',
                overflow: 'hidden', minWidth: 0
            }},
                // 1. Filename row
                React.createElement('span', {style: {
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    minWidth: 0,
                    lineHeight: '1.2'
                }}, filename),
                
                // 2. Sub-row: Chart icon directly adjacent to preview text to save vertical space
                React.createElement('div', {style: { 
                    display: 'flex', 
                    alignItems: 'center', 
                    marginTop: '1px',
                    lineHeight: '1'
                }},
                    React.createElement('span', {style: {fontSize: '1em', marginRight: '4px'}}, '📈'),
                    React.createElement('span', {style: {
                        fontSize: '0.8em',
                        color: '#1565c0',
                        opacity: 0.75,
                        fontWeight: '400',
                    }}, 'Click to preview ➔')
                )
            )
        );
    });

    return React.createElement(
        'div',
        { style: { padding: '4px 0', width: '100%', overflow: 'hidden', minWidth: 0 } },
        fileItems
    );
};

// ===================================================================
// 4. SUPPLEMENTAL FILE LIST RENDERER
// ===================================================================
dagcomponentfuncs.SuppFileListRenderer = function (props) {
    if (!props.value || props.value.length === 0) {
        return React.createElement(
            'span',
            {
                style: {
                    color: '#aaa',
                    fontStyle: 'italic',
                    fontSize: '0.88em',
                    lineHeight: '1.25',
                    whiteSpace: 'normal',
                    display: 'inline-block',
                    maxWidth: '100%',
                }
            },
            'No supplemental files'
        );
    }
    var basePath = window.location.pathname.replace(/\/+$/, '');
    var subId = props.node && props.node.id ? String(props.node.id) : '';

    var fileItems = props.value.map(function(filename) {
        var fileUrl =
            basePath +
            '/supplemental-file/' +
            encodeURIComponent(subId) +
            '/' +
            encodeURIComponent(filename);

        return React.createElement('a', {
            key: filename,
            href: fileUrl,
            target: '_blank',
            rel: 'noopener noreferrer',
            onClick: function(e) { e.stopPropagation(); },
            style: {
                backgroundColor: '#fff3e0', border: '1px solid #ffb74d', borderRadius: '4px',
                padding: '2px 8px', marginBottom: '4px', cursor: 'pointer', width: 'fit-content', maxWidth: '100%',
                minHeight: '36px',
                display: 'flex', alignItems: 'center',
                fontSize: '0.9em', color: '#e65100', textDecoration: 'none',
                overflow: 'hidden', minWidth: 0,
                boxSizing: 'border-box'
            },
            title: 'Open or download ' + filename,
            onMouseOver: function(e){ e.currentTarget.style.backgroundColor = '#ffe0b2'; },
            onMouseOut:  function(e){ e.currentTarget.style.backgroundColor = '#fff3e0'; }
        },
            React.createElement('span', {style: {
                marginRight: '6px',
                fontSize: '1em',
                lineHeight: '1',
                flexShrink: 0
            }}, '📄'),
            React.createElement('span', {style: {
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                minWidth: 0,
                lineHeight: '1.2'
            }}, filename)
        );
    });
    return React.createElement(
        'div',
        { style: { padding: '4px 0', width: '100%', overflow: 'hidden', minWidth: 0 } },
        fileItems
    );
};

// ===================================================================
// 5. New Badge Renderer when new submissions get added
// ===================================================================
dagcomponentfuncs.SubmissionIdRenderer = function (props) {
    // Look directly at the row data flag
    var isNew = props.data && props.data.is_new;

    return React.createElement(
        'span',
        { style: { display: 'inline-flex', alignItems: 'center', gap: '6px' } },
        React.createElement('span', null, props.value),
        isNew && React.createElement(
            'span',
            {
                style: {
                    display: 'inline-block',
                    background: 'rgba(0,210,255,0.12)',
                    border: '1px solid rgba(0,210,255,0.45)',
                    color: '#00d2ff',
                    fontSize: '10px',
                    fontWeight: '600',
                    padding: '1px 7px',
                    borderRadius: '10px',
                    letterSpacing: '0.04em',
                    lineHeight: '1.6'
                }
            },
            'NEW'
        )
    );
};

// ===================================================================
// 6. VALIDATION SUMMARY RENDERER (Errors + Warnings Badges)
// ===================================================================
// ===================================================================
// 5. VALIDATION SUMMARY RENDERER (Errors + Warnings Badges)
// ===================================================================
(function ensureValidationContainerStyle() {
    if (typeof document === 'undefined' || document.getElementById('portal-val-container-css')) {
        return;
    }
    var style = document.createElement('style');
    style.id = 'portal-val-container-css';
    style.textContent =
        '.portal-val-cell {' +
        '  container-type: inline-size;' +
        '  width: 100%;' +
        '  height: 100%;' +
        '  display: flex;' +
        '  align-items: center;' +
        '}' +
        '.portal-val-badges {' +
        '  display: flex;' +
        '  flex-direction: row;' +
        '  flex-wrap: nowrap;' +
        '  align-items: center;' +
        '  gap: 6px;' +
        '  line-height: 1;' +
        '}' +
        '.portal-val-pill {' +
        '  display: inline-flex;' +
        '  align-items: center;' +
        '  justify-content: center;' +
        '  height: 19px;' +
        '  min-height: 19px;' +
        '  max-height: 19px;' +
        '  line-height: 1;' +
        '  font-size: 11px;' +
        '  font-weight: 600;' +
        '  font-variant-numeric: tabular-nums;' +
        '  padding: 0 8px;' +
        '  border-radius: 999px;' +
        '  white-space: nowrap;' +
        '  box-sizing: border-box;' +
        '}' +
        '@container (max-width: 162px) {' +
        '  .portal-val-badges {' +
        '    flex-direction: column;' +
        '    align-items: flex-start;' +
        '    justify-content: center;' +
        '    gap: 2px;' +
        '  }' +
        '  .portal-val-pill {' +
        '    height: 17px;' +
        '    min-height: 17px;' +
        '    max-height: 17px;' +
        '    padding: 0 7px;' +
        '  }' +
        '}';
    document.head.appendChild(style);
})();

dagcomponentfuncs.ValidationRenderer = function (props) {
    var data = props.data || {};
    var errors = data.error_count;
    var warnings = data.warning_count;

    if (errors === null || errors === undefined) {
        return React.createElement(
            'span',
            { style: { color: '#777', fontStyle: 'italic', fontSize: '0.85em', lineHeight: '1.2' } },
            'Not validated'
        );
    }

    if (errors === 0 && (!warnings || warnings === 0)) {
        return React.createElement(
            'div',
            { className: 'portal-val-cell' },
            React.createElement(
                'span',
                {
                    className: 'portal-val-pill',
                    title: 'No validation errors or warnings',
                    style: {
                        backgroundColor: 'rgba(56, 217, 169, 0.14)',
                        border: '1px solid rgba(56, 217, 169, 0.50)',
                        color: '#63e6be',
                    }
                },
                '✓ Valid'
            )
        );
    }

    var badges = [];
    var tooltipParts = [];

    if (errors > 0) {
        var fullErr = errors + (errors === 1 ? ' error' : ' errors');
        tooltipParts.push(fullErr);
        badges.push(
            React.createElement(
                'span',
                {
                    key: 'err',
                    className: 'portal-val-pill',
                    style: {
                        backgroundColor: 'rgba(247, 111, 111, 0.16)',
                        border: '1px solid rgba(247, 111, 111, 0.55)',
                        color: '#ff8787',
                    }
                },
                fullErr
            )
        );
    }

    if (warnings > 0) {
        var fullWarn = warnings + (warnings === 1 ? ' warning' : ' warnings');
        tooltipParts.push(fullWarn);
        badges.push(
            React.createElement(
                'span',
                {
                    key: 'warn',
                    className: 'portal-val-pill',
                    style: {
                        backgroundColor: 'rgba(247, 180, 79, 0.14)',
                        border: '1px solid rgba(247, 180, 79, 0.50)',
                        color: '#ffc078',
                    }
                },
                fullWarn
            )
        );
    }

    return React.createElement(
        'div',
        { className: 'portal-val-cell', title: tooltipParts.join(', ') },
        React.createElement('div', { className: 'portal-val-badges' }, badges)
    );
};

dagcomponentfuncs.DateSubmittedRenderer = function (props) {
    if (!props.value) {
        return null;
    }

    var lines = String(props.value).split('\n').filter(function (l) {
        return l.trim().length > 0;
    });

    return React.createElement(
        'div',
        {
            style: {
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'center',
                gap: '6px',
                padding: '6px 0',
                lineHeight: '1.25',
            }
        },
        lines.map(function (line, idx) {
            var sepIdx = line.indexOf(': ');
            if (sepIdx === -1) {
                return React.createElement(
                    'div',
                    { key: idx, style: { whiteSpace: 'nowrap', fontSize: '12px', color: '#9ca3af' } },
                    line
                );
            }
            var entity = line.slice(0, sepIdx);
            var timestamp = line.slice(sepIdx + 2);
            return React.createElement(
                'div',
                {
                    key: idx,
                    style: {
                        display: 'flex',
                        alignItems: 'baseline',
                        gap: '6px',
                        whiteSpace: 'nowrap',
                        fontSize: '12px',
                    }
                },
                React.createElement(
                    'span',
                    { style: { fontWeight: '600', color: '#e5e7eb' } },
                    entity + ':'
                ),
                React.createElement(
                    'span',
                    { style: { color: '#9ca3af', fontVariantNumeric: 'tabular-nums' } },
                    timestamp
                )
            );
        })
    );
};

// ===================================================================
// AG Grid Comparators
// ===================================================================
var dagfuncs = window.dashAgGridFunctions = window.dashAgGridFunctions || {};

dagfuncs.compareLastSubmitted = function (valueA, valueB, nodeA, nodeB, isDescending) {
    var tsA = (nodeA && nodeA.data && Number(nodeA.data.last_submitted_ts)) || 0;
    var tsB = (nodeB && nodeB.data && Number(nodeB.data.last_submitted_ts)) || 0;

    // Keep unsubmitted rows (0) at the bottom regardless of sort direction
    if (tsA === 0 && tsB === 0) return 0;
    if (tsA === 0) return isDescending ? -1 : 1;
    if (tsB === 0) return isDescending ? 1 : -1;

    return tsA - tsB;
};