'use strict';
/*
 * The popup of an order's CDEK shipment (shop/admin/order_cdek.py, admin/shop/order/cdek.html): the searches of the
 * city and the pickup point, and the price that goes with the chosen tariff.
 */
{
    const $ = django.jQuery;
    const form = document.getElementById('cdek-form');
    const field = (name) => form.elements.namedItem(name);

    const searchError = document.getElementById('cdek-search-error');
    const failed = (response) => {
        searchError.textContent = response?.responseJSON?.error || 'Не удалось загрузить список, попробуйте ещё раз';
    };

    // The destination

    const city = $('#id_city');
    const point = $('#id_point');

    const toDoor = () => field('mode').value === 'door';
    let points = null;  // the request of the city's points, null until they are asked for
    let pointsError = '';

    // The points of the city, all of them at once: select2 searches in them by the code and the address
    const loadPoints = () => {
        const chosen = point.val();
        if (!city.val() || points || toDoor()) {
            return;
        }
        const asked = points = $.getJSON(form.dataset.points, {city: city.val()});
        asked.done((data) => {
            if (points !== asked) {
                return;  // another city has been chosen meanwhile
            }
            pointsError = data.results.length ? '' : 'В этом городе нет подходящих пунктов выдачи';
            showMode();
            for (const {id, text} of data.results) {
                if (id !== chosen) {
                    point.append(new Option(text, id));
                }
            }
        }).fail((response) => {
            if (points === asked) {
                points = null;
                if (!toDoor()) {
                    failed(response);
                }
            }
        });
    };

    const showMode = () => {
        document.getElementById('cdek-point-row').hidden = toDoor();
        searchError.textContent = toDoor() ? '' : pointsError;
    };

    city.select2({
        language: 'ru',
        minimumInputLength: 2,
        ajax: {
            url: form.dataset.cities,
            delay: 250,
            data: (params) => ({q: params.term}),
            error: (response) => {
                if (response.statusText !== 'abort') {  // the search goes on with another letter
                    failed(response);
                }
            },
        },
    }).on('select2:select', (event) => {
        field('city_name').value = event.params.data.text;
        field('point_name').value = '';
        point.empty().append(new Option('', '')).trigger('change');
        points = null;
        pointsError = '';
        showMode();
        loadPoints();
    });

    point.select2({language: 'ru', placeholder: 'Выберите пункт'}).on('select2:select', (event) => {
        field('point_name').value = event.params.data.text;
    });

    for (const radio of form.querySelectorAll('input[name=mode]')) {
        radio.addEventListener('change', () => {
            showMode();
            loadPoints();
        });
    }
    showMode();
    loadPoints();

    // The tariff

    form.addEventListener('change', (event) => {
        if (event.target.name === 'tariff' && event.target.dataset.price) {
            field('delivery_price').value = event.target.dataset.price;
        }
    });
}
